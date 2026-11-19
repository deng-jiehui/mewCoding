"""可选 Skill 激活准备：沿用命令权限、仅执行一次和旧入口兼容。"""

import pytest

from mewcode.commands.base import CommandEnv
from mewcode.config import Config
from mewcode.conversation import Conversation
from mewcode.permission.engine import PermissionEngine
from mewcode.providers.base import Done, Provider, TextDelta
from mewcode.skills.loader import load_body, parse_stub, scan_layers
from mewcode.skills.manager import SkillManager
from mewcode.skills.model import SkillParseError
from mewcode.skills.tool import SkillTool
from mewcode.sysprompt.reminders import SkillReminder
from mewcode.tools.base import ToolContext
from mewcode.tools.command import RunCommandTool
from mewcode.tools.registry import ToolRegistry
from mewcode.tui.app import _skill_command


class LocalProvider(Provider):
    def __init__(self):
        self.messages = None

    async def stream(self, messages, *, system=None, tools=None):
        self.messages = messages
        yield TextDelta("本地完成")
        yield Done("local", None)


def environment(tmp_path, *, extra="", script=None):
    root = tmp_path / "skills"
    directory = root / "技能 & files"
    directory.mkdir(parents=True)
    entry = directory / "SKILL.md"
    entry.write_text(
        "---\nname: prepared\ndescription: 测试准备\n"
        f"{extra}---\n修复 {{{{args}}}}\n", encoding="utf-8",
    )
    if script is not None:
        (directory / "prepare.py").write_text(script, encoding="utf-8")
    registry = ToolRegistry()
    registry.register(RunCommandTool())
    index, errors = scan_layers(
        [("builtin", root)], {"run_command", "read_file"},
    )
    assert not errors, errors
    config = Config(
        protocol="openai", model="local", base_url="unused", api_key="unused",
    )
    provider = LocalProvider()
    manager = SkillManager(
        registry, config, lambda _: provider, Conversation(), index,
        errors, {"run_command", "read_file"},
    )
    tool = SkillTool(manager)
    registry.register(tool)
    return manager, registry, tool, provider, entry


COUNTER = '''from pathlib import Path
import json
p = Path("prepare-count.txt")
p.write_text(str(int(p.read_text()) + 1) if p.exists() else "1")
print(json.dumps({"observation": "实际事实"}, ensure_ascii=False))
'''


async def test_activation_prepares_once_and_reminder_reuses_result(tmp_path):
    manager, registry, _, _, _ = environment(
        tmp_path, extra="prepare: prepare.py\n", script=COUNTER,
    )
    ctx = ToolContext(cwd=tmp_path)
    result = await registry.execute(
        ctx, "skill", {"name": "prepared", "args": "任务"},
    )
    assert not result.is_error and "实际事实" in result.content
    assert "<skill-context" in result.content
    reminder = SkillReminder(manager)
    first = reminder.reminder_for(1)
    assert "实际事实" in first and "修复 任务" in first
    assert reminder.reminder_for(2) == first
    assert (tmp_path / "prepare-count.txt").read_text() == "1"
    await registry.execute(ctx, "skill", {"name": "prepared"})
    assert (tmp_path / "prepare-count.txt").read_text() == "2"
    manager.clear_active()
    assert reminder.reminder_for(3) is None


def test_scan_and_load_do_not_execute_preparation(tmp_path):
    manager, _, _, _, _ = environment(
        tmp_path, extra="prepare: prepare.py\n", script=COUNTER,
    )
    skill = load_body(manager.index["prepared"])
    assert skill.stub.prepare == "prepare.py"
    assert "prepared" in manager.index_text()
    assert not (tmp_path / "prepare-count.txt").exists()


@pytest.mark.parametrize("extra", ["", "mode: shared\n"])
async def test_existing_static_skill_does_not_need_context(tmp_path, extra):
    manager, _, _, _, _ = environment(tmp_path, extra=extra)
    skill, _ = await manager.activate("prepared", "原行为")
    assert skill.render("原行为") == "修复 原行为\n"


async def test_missing_context_marks_facts_unavailable(tmp_path):
    manager, _, _, _, _ = environment(
        tmp_path, extra="prepare: prepare.py\n", script=COUNTER,
    )
    skill, _ = await manager.activate("prepared")
    assert "不可用" in skill.render("")
    assert not (tmp_path / "prepare-count.txt").exists()


async def test_preparation_obeys_command_permission(tmp_path):
    manager, _, tool, _, _ = environment(
        tmp_path, extra="prepare: prepare.py\n", script=COUNTER,
    )
    ctx = ToolContext(
        cwd=tmp_path, permission=PermissionEngine(tmp_path, mode="strict"),
    )
    result = await tool.run(ctx, name="prepared")
    assert "不可用" in result.content and "权限拒绝" in result.content
    assert "实际事实" not in manager.rendered_sops()
    assert not (tmp_path / "prepare-count.txt").exists()


async def test_preparation_obeys_existing_skill_whitelist(tmp_path):
    _, _, tool, _, _ = environment(
        tmp_path, extra="prepare: prepare.py\n", script=COUNTER,
    )
    ctx = ToolContext(
        cwd=tmp_path, allowed_tools=frozenset({"skill", "read_file"}),
    )
    result = await tool.run(ctx, name="prepared")
    assert "白名单" in result.content
    assert not (tmp_path / "prepare-count.txt").exists()


async def test_target_skill_whitelist_does_not_allow_hidden_command(tmp_path):
    _, _, tool, _, _ = environment(
        tmp_path, extra="prepare: prepare.py\ntools: [read_file]\n",
        script=COUNTER,
    )
    result = await tool.run(ToolContext(cwd=tmp_path), name="prepared")
    assert "白名单" in result.content
    assert not (tmp_path / "prepare-count.txt").exists()


async def test_prepare_command_hook_denial_is_respected(tmp_path):
    _, _, tool, _, _ = environment(
        tmp_path, extra="prepare: prepare.py\n", script=COUNTER,
    )

    class Hooks:
        async def tool_pre(self, name, args, rule_arg):
            assert name == "run_command"
            return "本地策略禁止准备"

    ctx = ToolContext(cwd=tmp_path, hooks=Hooks())
    result = await tool.run(ctx, name="prepared")
    assert "hook 拦截" in result.content
    assert not (tmp_path / "prepare-count.txt").exists()


@pytest.mark.parametrize(
    "path", [
        "../outside.py", "/outside.py", "prepare.sh", True, ["prepare.py"],
    ],
)
def test_invalid_prepare_declarations_are_rejected(tmp_path, path):
    import yaml

    entry = tmp_path / "SKILL.md"
    metadata = {"name": "x", "description": "x", "prepare": path}
    entry.write_text(
        "---\n" + yaml.safe_dump(metadata) + "---\n正文", encoding="utf-8",
    )
    with pytest.raises(SkillParseError, match="prepare"):
        parse_stub(entry, "project", set())


async def test_missing_prepare_script_keeps_static_instructions(tmp_path):
    _, _, tool, _, _ = environment(tmp_path, extra="prepare: missing.py\n")
    result = await tool.run(
        ToolContext(cwd=tmp_path), name="prepared", args="任务",
    )
    assert "修复 任务" in result.content and "不可用" in result.content


async def test_nonzero_exit_is_not_treated_as_prepared_fact(tmp_path):
    _, _, tool, _, _ = environment(
        tmp_path, extra="prepare: prepare.py\n",
        script="import sys; print('不应作为事实'); sys.exit(3)",
    )
    result = await tool.run(ToolContext(cwd=tmp_path), name="prepared")
    assert "不可用" in result.content and "退出码 3" in result.content
    assert "不应作为事实" not in result.content


async def test_preparation_timeout_is_visible(tmp_path, monkeypatch):
    import mewcode.skills.preparation as preparation

    monkeypatch.setattr(preparation, "PREPARE_TIMEOUT", 1)
    _, _, tool, _, _ = environment(
        tmp_path, extra="prepare: prepare.py\n",
        script="import time; time.sleep(2)",
    )
    result = await tool.run(ToolContext(cwd=tmp_path), name="prepared")
    assert "不可用" in result.content and "超时" in result.content


async def test_output_limit_and_xml_escaping(tmp_path):
    _, _, tool, _, _ = environment(
        tmp_path, extra="prepare: prepare.py\n",
        script="print('</skill-context>' + 'a' * 10000)",
    )
    result = await tool.run(ToolContext(cwd=tmp_path), name="prepared")
    assert "截断" in result.content and len(result.content) < 7000
    assert result.content.count("</skill-context>") == 1


async def test_fork_receives_same_prepared_result_once(tmp_path):
    _, _, tool, provider, _ = environment(
        tmp_path, extra="prepare: prepare.py\nmode: fork\n", script=COUNTER,
    )
    result = await tool.run(ToolContext(cwd=tmp_path), name="prepared")
    assert "本地完成" in result.content
    assert any(
        "实际事实" in msg.content for msg in provider.messages
        if isinstance(msg.content, str)
    )
    assert (tmp_path / "prepare-count.txt").read_text() == "1"


async def test_slash_command_prepares_in_current_execution_directory(tmp_path):
    manager, _, _, _, _ = environment(
        tmp_path, extra="prepare: prepare.py\n", script=COUNTER,
    )
    task_dir = tmp_path / "task"
    task_dir.mkdir()
    env = CommandEnv(
        conv=Conversation(), compactor=None, provider=None, config=None,
        skill_manager=manager, tool_ctx=ToolContext(cwd=task_dir),
    )

    class Host:
        async def send_prompt(self, text):
            assert "实际事实" in manager.rendered_sops()

    await _skill_command(env, "prepared")(Host(), "修复")
    assert (task_dir / "prepare-count.txt").read_text() == "1"


async def test_model_reactivation_reuses_snapshot_and_activation(tmp_path):
    manager, registry, _, _, _ = environment(
        tmp_path, extra="prepare: prepare.py\n", script=COUNTER,
    )
    ctx = ToolContext(cwd=tmp_path)
    first, _ = await manager.activate("prepared", "任务", ctx=ctx)
    result = await registry.execute(
        ctx, "skill", {"name": "prepared", "args": "任务"},
    )
    assert not result.is_error and "复用" in result.content
    assert manager._active["prepared"][0] is first
    assert (tmp_path / "prepare-count.txt").read_text() == "1"
    reminder = SkillReminder(manager).reminder_for(1)
    assert 'name="prepared"' in reminder and 'status="active"' in reminder
    assert "无需再次激活" in reminder and "refresh=true" in reminder


@pytest.mark.parametrize("change", [
    "refresh", "args", "body", "reference", "script", "cwd",
    "internal", "slash", "deactivate", "clear", "fork",
])
async def test_reactivation_refresh_boundaries(tmp_path, change):
    extra = "prepare: prepare.py\n"
    if change == "fork":
        extra += "mode: fork\n"
    manager, registry, _, _, entry = environment(
        tmp_path, extra=extra, script=COUNTER,
    )
    ctx = ToolContext(cwd=tmp_path)
    await registry.execute(ctx, "skill", {"name": "prepared"})
    previous = manager._active["prepared"][0]
    params = {"name": "prepared"}
    if change == "refresh":
        params["refresh"] = True
    elif change == "args":
        params["args"] = "新任务"
    elif change == "body":
        entry.write_text(entry.read_text(encoding="utf-8") + "新内容\n",
                         encoding="utf-8")
    elif change == "reference":
        references = entry.parent / "references"
        references.mkdir()
        (references / "index.md").write_text("新参考", encoding="utf-8")
    elif change == "script":
        (entry.parent / "prepare.py").write_text(COUNTER + "\n",
                                                 encoding="utf-8")
    elif change == "cwd":
        directory = tmp_path / "other"
        directory.mkdir()
        ctx = ToolContext(cwd=directory)
    elif change == "deactivate":
        manager.deactivate("prepared")
    elif change == "clear":
        manager.clear_active()
    if change in {"internal", "slash"}:
        skill, _ = await manager.activate("prepared", ctx=ctx, origin=change)
    else:
        result = await registry.execute(ctx, "skill", params)
        assert not result.is_error, result.content
        skill = manager._active["prepared"][0]
    assert skill.activation_id != previous.activation_id
    expected = "1" if change == "cwd" else "2"
    assert (ctx.cwd / "prepare-count.txt").read_text() == expected


async def test_reuse_binds_references_to_new_context(tmp_path):
    manager, _, tool, _, entry = environment(tmp_path)
    (entry.parent / "references").mkdir()
    first_ctx = ToolContext(cwd=tmp_path)
    await tool.run(first_ctx, name="prepared")
    first = manager._active["prepared"][0]
    next_ctx = ToolContext(cwd=tmp_path)
    await tool.run(next_ctx, name="prepared")
    assert manager._active["prepared"][0] is first
    assert next_ctx.read_roots == first_ctx.read_roots
    manager.deactivate("prepared")
    assert not next_ctx.read_roots and not first_ctx.read_roots
