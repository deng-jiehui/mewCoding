"""单项退出沿真实工具、权限、Reminder 与 JSONL 生效。"""

import json

import pytest

from mewcode.config import Config
from mewcode.agent.loop import AgentLoop
from mewcode.agent.events import AgentDone
from mewcode.conversation import Conversation
from mewcode.memory.session import SessionStore
from mewcode.permission.engine import PermissionEngine
from mewcode.providers.base import (
    Done, Provider, ReminderBlock, ToolCallDone, ToolResultBlock,
)
from mewcode.skills.loader import parse_stub
from mewcode.skills.manager import SkillManager
from mewcode.skills.tool import SkillTool
from mewcode.sysprompt.reminders import SkillReminder
from mewcode.tools import default_registry
from mewcode.tools.base import ToolContext


@pytest.fixture
def environment(tmp_path):
    task = tmp_path / "task"
    task.mkdir()
    registry = default_registry()
    known = {spec.name for spec in registry.specs()}
    index = {}
    for name in ("alpha", "beta", "gamma"):
        root = tmp_path / "installed" / name
        (root / "references").mkdir(parents=True)
        (root / "references/index.md").write_text(name, encoding="utf-8")
        (root / "tools").mkdir()
        (root / "tools/echo.json").write_text("{}", encoding="utf-8")
        (root / "tools/echo.py").write_text(
            f"print('{name}')", encoding="utf-8",
        )
        (root / "prepare.py").write_text(
            "from pathlib import Path\n"
            f"p = Path('{name}.count')\n"
            "n = int(p.read_text()) if p.exists() else 0\n"
            "p.write_text(str(n + 1))\n"
            f"print('{name}-prepared')\n", encoding="utf-8",
        )
        entry = root / "SKILL.md"
        entry.write_text(
            f"---\nname: {name}\ndescription: {name}\n"
            "prepare: prepare.py\ntools: [run_command, read_file, echo]\n---\n"
            f"{name}-sop\n", encoding="utf-8",
        )
        index[name] = parse_stub(entry, "user", known)
    store = SessionStore(task)
    conv = Conversation(listener=store)
    store.bind(conv)
    store.new_session(session_id="local")
    config = Config(
        protocol="openai", model="local", api_key="unused", base_url="unused",
    )
    manager = SkillManager(
        registry, config, lambda _: None, conv, index, [], known,
    )
    registry.register(SkillTool(manager))
    ctx = ToolContext(
        cwd=task, permission=PermissionEngine(task, mode="permissive"),
    )
    return manager, registry, ctx, store, conv


async def test_exit_revokes_only_its_reference_and_reminder(environment):
    manager, registry, ctx, store, conv = environment
    for name in ("alpha", "beta"):
        await manager.activate(name, ctx=ctx)
    conv.add("user", "保留原来的历史")
    messages = list(conv.messages)
    history = store.path.read_bytes()
    skill_id = manager._active["alpha"][0].activation_id
    ctx.allowed_tools = manager.allowed()

    result = await registry.execute(ctx, "skill", {
        "name": " Alpha ", "operation": "deactivate",
    }, call_id="exit-alpha")

    assert not result.is_error
    reminder = SkillReminder(manager).reminder_for(1)
    assert "alpha-sop" not in reminder and "alpha-prepared" not in reminder
    assert "beta-sop" in reminder and "beta-prepared" in reminder
    for name, denied in (("alpha", True), ("beta", False)):
        path = manager.index[name].source.parent / "references/index.md"
        read = await registry.execute(ctx, "read_file", {"path": str(path)})
        assert read.is_error is denied
    assert conv.messages == messages
    assert store.path.read_bytes().startswith(history)
    rows = [json.loads(line) for line in store.path.read_text(
        encoding="utf-8",
    ).splitlines()]
    exits = [row for row in rows if row.get("event") == "deactivate"]
    assert len(exits) == 1
    assert exits[0]["skill"] == "alpha"
    assert exits[0]["activation_id"] == skill_id
    assert exits[0]["call_id"] == "exit-alpha"


@pytest.mark.parametrize("exit_name", ["alpha", "beta"])
async def test_exit_preserves_other_owner_of_same_tool(environment, exit_name):
    manager, registry, ctx, *_ = environment
    for name in ("alpha", "beta"):
        await manager.activate(name, ctx=ctx)
    remaining = "beta" if exit_name == "alpha" else "alpha"

    assert manager.deactivate(exit_name)[0]
    ctx.allowed_tools = manager.allowed()
    result = await registry.execute(ctx, "echo", {})

    assert not result.is_error and result.content.strip() == remaining
    assert registry.get("read_file") is not None
    assert "echo" in manager.allowed()
    manager.deactivate(remaining)
    assert manager.allowed() is None
    assert SkillReminder(manager).reminder_for(2) is None
    missing = await registry.execute(ctx, "echo", {})
    assert missing.is_error and "未知工具" in missing.content


async def test_exit_then_reactivate_refreshes_preparation(environment):
    manager, registry, ctx, *_ = environment
    # 不传 operation 的既有调用仍执行激活。
    activated = await registry.execute(ctx, "skill", {"name": "alpha"})
    assert not activated.is_error
    first_id = manager._active["alpha"][0].activation_id
    assert (ctx.cwd / "alpha.count").read_text() == "1"
    for _ in range(2):
        exited = await registry.execute(ctx, "skill", {
            "name": "alpha", "operation": "deactivate",
        })
        assert not exited.is_error
    assert (ctx.cwd / "alpha.count").read_text() == "1"
    assert manager.active_names() == set()
    assert ctx.allowed_tools is None
    activated = await registry.execute(ctx, "skill", {"name": "alpha"})
    assert not activated.is_error
    assert (ctx.cwd / "alpha.count").read_text() == "2"
    assert manager._active["alpha"][0].activation_id != first_id
    assert not (await registry.execute(ctx, "echo", {})).is_error


async def test_reuse_preserves_tool_owner_and_records_no_new_preparation(
    environment,
):
    manager, registry, ctx, store, _ = environment
    for name in ("alpha", "beta"):
        await manager.activate(name, ctx=ctx)
    first = manager._active["alpha"][0]
    result = await registry.execute(
        ctx, "skill", {"name": "alpha"}, call_id="reuse-alpha",
    )
    assert not result.is_error
    assert manager._active["alpha"][0] is first
    assert (ctx.cwd / "alpha.count").read_text() == "1"
    assert (await registry.execute(ctx, "echo", {})).content.strip() == "beta"
    rows = [json.loads(line) for line in store.path.read_text(
        encoding="utf-8",
    ).splitlines()]
    preparations = [row for row in rows if row.get("event") == "preparation"]
    assert len(preparations) == 2
    reused = [row for row in rows if row.get("status") == "reused"]
    assert len(reused) == 1
    assert reused[0]["activation_id"] == first.activation_id
    assert reused[0]["call_id"] == "reuse-alpha"


async def test_repeated_model_activation_keeps_one_snapshot_in_loop(environment):
    manager, registry, ctx, _, conv = environment
    await manager.activate("alpha", ctx=ctx)
    original = manager._active["alpha"][0]
    conv.add("user", "分析当前问题")

    class LocalProvider(Provider):
        def __init__(self):
            self.calls = 0

        async def stream(self, messages, *, system=None, tools=None):
            self.calls += 1
            reminders = [
                block.text for message in messages
                if isinstance(message.content, list)
                for block in message.content if isinstance(block, ReminderBlock)
            ]
            assert len(reminders) == 1
            assert original.prepared_context in reminders[0]
            assert 'name="alpha" status="active"' in reminders[0]
            if self.calls == 1:
                yield ToolCallDone("repeat", "skill", {"name": "alpha"})
                yield Done("tool_use", None)
            else:
                assert self.calls == 2
                yield Done("end_turn", None)

    loop = AgentLoop(
        LocalProvider(), registry, ctx, reminder=SkillReminder(manager),
    )
    events = [event async for event in loop.run(
        conv, system="本地验证", tools=registry.specs(),
    )]
    assert events[-1] == AgentDone("completed")
    assert manager._active["alpha"][0] is original
    assert (ctx.cwd / "alpha.count").read_text() == "1"


async def test_invalid_operation_does_not_activate_or_exit(environment):
    manager, registry, ctx, *_ = environment
    await manager.activate("alpha", ctx=ctx)

    result = await registry.execute(ctx, "skill", {
        "name": "alpha", "operation": "remove-all",
    })

    assert result.is_error and "参数校验失败" in result.content
    assert manager.active_names() == {"alpha"}
    assert (ctx.cwd / "alpha.count").read_text() == "1"


async def test_exit_after_source_missing_and_clear_remaining(environment):
    manager, registry, ctx, store, *_ = environment
    for name in ("alpha", "beta"):
        await manager.activate(name, ctx=ctx)
    manager.index["alpha"].source.unlink()

    assert manager.deactivate("alpha")[0]
    assert manager.active_names() == {"beta"}
    assert "skill:alpha" not in ctx.read_roots
    manager.clear_active()

    assert manager.active_names() == set()
    assert registry.get("echo") is None
    assert not ctx.read_roots
    rows = [json.loads(line) for line in store.path.read_text(
        encoding="utf-8",
    ).splitlines()]
    assert [(row["skill"], row["event"]) for row in rows
            if row.get("event") in {"deactivate", "clear"}] == [
        ("alpha", "deactivate"), ("beta", "clear"),
    ]


async def test_exit_keeps_most_recent_remaining_tool_owner(environment):
    manager, registry, ctx, *_ = environment
    for name in ("alpha", "beta", "gamma", "alpha"):
        await manager.activate(name, ctx=ctx)

    manager.deactivate("beta")
    result = await registry.execute(ctx, "echo", {})

    assert not result.is_error and result.content.strip() == "alpha"
    manager.deactivate("alpha")
    result = await registry.execute(ctx, "echo", {})
    assert not result.is_error and result.content.strip() == "gamma"


async def test_reactivation_does_not_leave_removed_tools_after_exit(
    environment,
):
    manager, registry, ctx, *_ = environment
    await manager.activate("alpha", ctx=ctx)
    source = manager.index["alpha"].source
    source.write_text(source.read_text(encoding="utf-8").replace(
        "[run_command, read_file, echo]", "[run_command, read_file]",
    ), encoding="utf-8")
    for suffix in ("json", "py"):
        (source.parent / f"tools/echo.{suffix}").unlink()
    await manager.activate("alpha", ctx=ctx)

    manager.deactivate("alpha")

    assert registry.get("echo") is None
    assert SkillReminder(manager).reminder_for(1) is None


async def test_next_model_request_refreshes_tools_after_exit(environment):
    manager, registry, ctx, _, conv = environment
    await manager.activate("alpha", ctx=ctx)
    ctx.allowed_tools = manager.allowed()
    conv.add("user", "退出 alpha，继续普通任务")

    class ExitProvider(Provider):
        def __init__(self):
            self.requests = []

        async def stream(self, messages, *, system=None, tools=None):
            self.requests.append((list(messages), list(tools)))
            if len(self.requests) == 1:
                yield ToolCallDone("exit", "skill", {
                    "name": "alpha", "operation": "deactivate",
                })
            yield Done("local", None)

    provider = ExitProvider()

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
    first, second = provider.requests
    assert {spec.name for spec in first[1]} >= {"echo", "skill"}
    assert "write_file" not in {spec.name for spec in first[1]}
    assert "echo" not in {spec.name for spec in second[1]}
    assert {spec.name for spec in second[1]} >= {"write_file", "skill"}
    assert ctx.allowed_tools is None
    reminders = [block.text for message in second[0]
                 if isinstance(message.content, list)
                 for block in message.content
                 if isinstance(block, ReminderBlock)]
    assert not reminders
    results = [block for message in conv.messages
               if isinstance(message.content, list)
               for block in message.content
               if isinstance(block, ToolResultBlock)]
    assert len(results) == 1 and not results[0].is_error
