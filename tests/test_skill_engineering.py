"""Skill 工程综合验收；使用本地 Provider 和真实工具，不联网。"""

import asyncio
import json
from pathlib import Path
import xml.etree.ElementTree as ET

import pytest

from mewcode.agent.events import AgentDone
from mewcode.agent.loop import AgentLoop
from mewcode.config import Config
from mewcode.conversation import Conversation
from mewcode.memory.session import SessionStore
from mewcode.permission.engine import PermissionEngine
from mewcode.permission.rules import Rule
from mewcode.providers.base import (
    Done, Provider, TextDelta, ToolCallDone, ToolResultBlock,
)
from mewcode.skills.loader import scan_layers
from mewcode.skills.manager import SkillManager
from mewcode.skills.tool import SkillTool
from mewcode.sysprompt.reminders import SkillReminder
from mewcode.tools import default_registry
from mewcode.tools.base import ToolContext


REFERENCE = "REFERENCE_ONLY_ON_DEMAND"
PREPARE = '''from pathlib import Path
import json
p = Path("prepare.count")
p.write_text(str(int(p.read_text()) + 1) if p.exists() else "1")
print(json.dumps({"observed": Path("value.txt").read_text()}))
'''
BUILTIN = (
    Path(__file__).resolve().parents[1] / "src/mewcode/skills/builtin"
)


def message_text(messages):
    parts = []
    for message in messages:
        if isinstance(message.content, str):
            parts.append(message.content)
        else:
            for block in message.content:
                if isinstance(block, ToolResultBlock):
                    parts.append(block.content)
                elif hasattr(block, "text"):
                    parts.append(block.text)
    return "\n".join(parts)


class ReferenceProvider(Provider):
    """只预设读取动作，实际内容与权限由原工具决定。"""

    def __init__(self, reference):
        self.reference = reference
        self.requests = []
        self.result = None

    async def stream(self, messages, *, system=None, tools=None):
        self.requests.append(list(messages))
        results = [
            block for message in messages
            if isinstance(message.content, list) for block in message.content
            if isinstance(block, ToolResultBlock)
            and block.tool_use_id == "read-reference"
        ]
        if not results:
            yield ToolCallDone("read-reference", "read_file", {
                "path": str(self.reference),
            })
        else:
            self.result = results[-1]
            yield TextDelta("本地参考读取结束")
        yield Done("local", None)


def environment(tmp_path, *, layout="directory", mode="shared", failure=None):
    task = tmp_path / "task"
    task.mkdir()
    (task / "value.txt").write_text("v1", encoding="utf-8")
    root = tmp_path / "installed"
    resources = root / "example" if layout == "directory" else root
    references = resources / "references"
    references.mkdir(parents=True)
    reference = references / "index.md"
    reference.write_text(REFERENCE, encoding="utf-8")
    entry = resources / ("SKILL.md" if layout == "directory" else "example.md")
    entry.write_text(
        "---\nname: example\ndescription: example\n"
        f"mode: {mode}\ntools: [run_command, read_file]\n"
        "prepare: prepare.py\n---\nSTATIC_METHOD_V1 {{args}}\n",
        encoding="utf-8",
    )
    if failure != "missing":
        script = PREPARE if failure is None else (
            "print('UNTRUSTED_FAILURE_STDOUT')\nraise SystemExit(3)\n"
        )
        (resources / "prepare.py").write_text(script, encoding="utf-8")
    registry = default_registry()
    known = {spec.name for spec in registry.specs()} | {"skill"}
    index, errors = scan_layers([("user", root)], known)
    assert not errors
    store = SessionStore(task)
    conv = Conversation(listener=store)
    store.bind(conv)
    store.new_session(session_id="engineering")
    config = Config(
        protocol="openai", model="local", api_key="unused", base_url="unused",
    )
    providers = []

    def factory(_):
        provider = ReferenceProvider(reference)
        providers.append(provider)
        return provider

    manager = SkillManager(
        registry, config, factory, conv, index, errors, known,
    )
    registry.register(SkillTool(manager))

    def approve(tool, detail):
        future = asyncio.get_running_loop().create_future()
        future.set_result("y")
        return future

    ctx = ToolContext(
        cwd=task, permission=PermissionEngine(task, mode="permissive"),
        permission_ask=approve,
    )
    return manager, registry, ctx, store, conv, providers, reference


async def use_skill(env):
    manager, registry, ctx, _, conv, providers, reference = env
    result = await registry.execute(ctx, "skill", {
        "name": "example", "args": "任务参数",
    }, call_id="activate-example")
    assert not result.is_error
    if manager.index["example"].mode == "shared":
        provider = ReferenceProvider(reference)
        providers.append(provider)
        conv.add("user", "按需读取参考")

        def current_tools():
            ctx.allowed_tools = manager.allowed()
            return registry.specs_filtered(allowed=ctx.allowed_tools)

        loop = AgentLoop(
            provider, registry, ctx, reminder=SkillReminder(manager),
            tools_factory=current_tools,
        )
        events = [event async for event in loop.run(
            conv, system="local", tools=current_tools(),
        )]
        assert events[-1] == AgentDone("completed")
    return providers[-1]


@pytest.mark.parametrize("layout", ["single", "directory"])
@pytest.mark.parametrize("mode", ["shared", "fork"])
async def test_lifecycle_preserves_resource_and_snapshot_boundaries(
    tmp_path, layout, mode,
):
    env = environment(tmp_path, layout=layout, mode=mode)
    manager, registry, ctx, store, _, _, reference = env
    count = ctx.cwd / "prepare.count"
    assert "example" in manager.index_text()
    assert not count.exists()
    provider = await use_skill(env)
    assert provider.result and not provider.result.is_error
    assert REFERENCE in provider.result.content
    first_request = message_text(provider.requests[0])
    assert "STATIC_METHOD_V1 任务参数" in first_request
    assert REFERENCE not in first_request
    assert str(reference.parent.parent.resolve()) in first_request
    skill = manager._active["example"][0]
    snapshot = ET.fromstring(skill.prepared_context)
    assert snapshot.attrib["status"] == "available"
    assert json.loads(snapshot.text.strip().splitlines()[-1]) == {
        "observed": "v1",
    }
    assert count.read_text() == "1"
    reminder = SkillReminder(manager)
    assert reminder.reminder_for(1) == reminder.reminder_for(2)
    assert count.read_text() == "1"
    rows = [json.loads(line) for line in store.path.read_text(
        encoding="utf-8",
    ).splitlines()]
    reads = [row for row in rows if row.get("event") == "reference"]
    if mode == "fork":
        assert not reads
        fork = next(row for row in rows if row.get("event") == "fork")
        child = [json.loads(line) for line in Path(
            fork["session_path"],
        ).read_text(encoding="utf-8").splitlines()]
        reads = [row for row in child if row.get("event") == "reference"]
        assert reads[0]["parent_session_path"] == str(store.path)
    assert len(reads) == 1 and reads[0]["status"] == "succeeded"
    assert reads[0]["activation_id"] == skill.activation_id

    # 显式热更新刷新方法与事实；使用记录保留原激活身份。
    (ctx.cwd / "value.txt").write_text("v2", encoding="utf-8")
    entry = manager.index["example"].source
    entry.write_text(entry.read_text(encoding="utf-8").replace(
        "STATIC_METHOD_V1", "STATIC_METHOD_V2",
    ), encoding="utf-8")
    await registry.execute(ctx, "skill", {"name": "example"})
    refreshed = manager._active["example"][0]
    assert refreshed.activation_id != skill.activation_id
    assert refreshed.content_hash != skill.content_hash
    assert "STATIC_METHOD_V2" in refreshed.render("")
    refreshed_snapshot = ET.fromstring(refreshed.prepared_context)
    assert json.loads(refreshed_snapshot.text.strip().splitlines()[-1]) == {
        "observed": "v2",
    }
    assert count.read_text() == "2"

    exited = await registry.execute(ctx, "skill", {
        "name": "example", "operation": "deactivate",
    }, call_id="exit-example")
    assert not exited.is_error and reminder.reminder_for(3) is None
    assert ctx.allowed_tools is None
    denied = await registry.execute(ctx, "read_file", {"path": str(reference)})
    assert denied.is_error and "沙箱" in denied.content
    assert count.read_text() == "2"
    assert reference.read_text(encoding="utf-8") == REFERENCE


@pytest.mark.parametrize("mode", ["shared", "fork"])
@pytest.mark.parametrize("failure", ["missing", "nonzero"])
async def test_unavailable_facts_still_reach_real_consumer(
    tmp_path, mode, failure,
):
    env = environment(tmp_path, mode=mode, failure=failure)
    manager, registry, ctx, *_ = env
    provider = await use_skill(env)

    first_request = message_text(provider.requests[0])
    assert "STATIC_METHOD_V1 任务参数" in first_request
    assert 'status="unavailable"' in first_request
    assert "UNTRUSTED_FAILURE_STDOUT" not in first_request
    assert not provider.result.is_error
    if failure == "nonzero":
        assert "退出码 3" in first_request
    else:
        assert "不存在" in first_request
    await registry.execute(ctx, "skill", {
        "name": "example", "operation": "deactivate",
    })
    assert manager.rendered_sops() is None


@pytest.mark.parametrize("gate,reason", [
    ("plan", "计划模式"), ("rule", "规则"), ("hook", "hook"),
])
async def test_deactivation_preserves_existing_permission_gates(
    tmp_path, gate, reason,
):
    manager, registry, ctx, store, *_ = environment(tmp_path)
    await manager.activate("example", ctx=ctx)
    permission = ctx.permission
    if gate == "plan":
        ctx.allow_read_only = True
    elif gate == "rule":
        permission.rules.add_session(Rule("deny", "skill", "*", "session"))
    else:
        class DenyHook:
            async def tool_pre(self, name, args, rule_arg):
                return "技能操作被拒绝"

        ctx.hooks = DenyHook()

    result = await registry.execute(ctx, "skill", {
        "name": "example", "operation": "deactivate",
    })

    assert result.is_error
    assert reason in result.content
    assert manager.active_names() == {"example"}
    assert ctx.permission is permission
    assert permission.mode == "permissive"
    assert "skill:example" in ctx.read_roots
    assert (ctx.cwd / "prepare.count").read_text() == "1"
    rows = [json.loads(line) for line in store.path.read_text(
        encoding="utf-8",
    ).splitlines()]
    assert not any(row.get("event") == "deactivate" for row in rows)


@pytest.mark.parametrize("name", ["commit", "code-review", "test"])
async def test_legacy_builtins_never_start_preparation(
    tmp_path, monkeypatch, name,
):
    async def forbidden_process(*args, **kwargs):
        pytest.fail("旧 Skill 激活或渲染不应启动准备进程")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", forbidden_process)
    monkeypatch.setattr(asyncio, "create_subprocess_shell", forbidden_process)

    class LocalProvider(Provider):
        async def stream(self, messages, *, system=None, tools=None):
            yield TextDelta("旧 Skill 本地接线结束")
            yield Done("local", None)

    registry = default_registry()
    known = {spec.name for spec in registry.specs()} | {"skill"}
    index, errors = scan_layers([("builtin", BUILTIN)], known)
    assert not errors
    manager = SkillManager(
        registry, Config(
            protocol="openai", model="local", api_key="unused",
            base_url="unused", session_persist=False,
        ), lambda _: LocalProvider(), Conversation(), index, errors, known,
    )
    registry.register(SkillTool(manager))
    ctx = ToolContext(cwd=tmp_path)
    result = await registry.execute(ctx, "skill", {
        "name": name, "args": "原调用",
    })

    assert not result.is_error
    assert manager.active_names() == {name}
    skill = manager._active[name][0]
    assert skill.prepared_context is None
    assert "<skill-context" not in SkillReminder(manager).reminder_for(1)
    if name != "test":
        assert "原调用" in result.content
    manager.clear_active()
    assert SkillReminder(manager).reminder_for(2) is None
