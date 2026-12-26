"""仅在本机可信检查失败后，把已点名且已写入的短文件重新交给主任务。"""

import pytest

from mewcode.agent.loop import AgentLoop
from mewcode.config import CollaborationConfig, Config
from mewcode.conversation import Conversation
from mewcode.providers.base import Done, TextDelta, ToolCallDone
from mewcode.providers.openai import OpenAIProvider
from mewcode.subagent.coordination import Collaboration
from mewcode.tools import ToolContext, ToolResult, default_registry

TASK = "请修改 handler.py 和 other.py 中的变量"


async def trial(
    root,
    monkeypatch,
    *,
    trusted=True,
    command="check",
    manual=True,
    lines=0,
    enable=True,
    denied=False,
    invalid=False,
    exit_code=1,
    compact=False,
):
    (root / "handler.py").write_bytes(b"cost = 2\n")
    (root / "other.py").write_bytes(b"rate = 1\n")
    config = Config(
        "openai",
        "test",
        "http://localhost:17400/v1",
        "test",
        collaboration=CollaborationConfig(mode="lead", local_action_choice=enable),
    )
    context = ToolContext(root)
    reg = default_registry()
    seen = []
    calls = []
    reader = reg.get("read_file")
    before = reader.run

    async def read(ctx, path, **kw):
        assert ctx is context
        seen.append(path)
        if len(seen) > 2 and denied:
            return ToolResult("已拒绝", is_error=True)
        return await before(ctx, path, **kw)

    monkeypatch.setattr(reader, "run", read)

    async def check(ctx, command, **kw):
        if invalid:
            (root / "handler.py").write_bytes(b"password='do_not_send'\n")
        return ToolResult(
            "verification", executed=True, exit_code=exit_code, is_error=bool(exit_code)
        )

    monkeypatch.setattr(reg.get("run_command"), "run", check)

    class Model(OpenAIProvider):
        async def stream(self, messages, *, system=None, tools=None):
            calls.append(self._payload(messages, system, tools))
            n = len(calls)
            if n == 1:
                yield ToolCallDone(
                    "edi",
                    "write_file",
                    {
                        "path": "handler.py",
                        "content": "cost = 7\n"
                        + "item_value = (20 + 15) * 100\n" * lines,
                    },
                )
            elif n == 2 and manual:
                yield ToolCallDone("run", "run_command", {"command": command})
            elif n == 3:
                yield ToolCallDone(
                    "edit2",
                    "edit_file",
                    {
                        "path": "handler.py",
                        "start_line": 1,
                        "end_line": 1,
                        "new_string": "cost = 4",
                    },
                )
            else:
                yield TextDelta("汇报")
            yield Done("stop", None)

    class Compact:
        async def before_request(self, conv, provider):
            from mewcode.providers.base import Message

            if len(calls) >= 2:
                return [Message("user", "已压缩")], []
            return conv.messages, []

    provider = Model(config)
    session = Conversation()
    session.add("user", TASK)
    loop = AgentLoop(
        provider,
        reg,
        context,
        collaboration=Collaboration(config, TASK),
        max_iterations=5,
        verification_commands=("check",),
        verification_trusted=trusted,
        compactor=Compact() if compact else None,
    )
    try:
        events = [e async for e in loop.run(session, system="exec", tools=reg.specs())]
        return calls, seen, session, events
    finally:
        await provider._client.aclose()
        await context.session.aclose()


@pytest.mark.parametrize("manual", [True, False])
async def test_after_failure_fresh_edit_coordinates_are_based_on_a_real_read(
    tmp_path, monkeypatch, manual
):
    calls, seen, session, events = await trial(tmp_path, monkeypatch, manual=manual)
    assert seen == ["handler.py", "other.py", "handler.py"]
    assert any("重新读取" in getattr(e, "message", "") for e in events)
    assert "1│cost = 7" in str(calls[2]["messages"])
    assert "1│cost = 7" not in str(session.messages)
    assert (tmp_path / "handler.py").read_bytes() == b"cost = 4\n"


@pytest.mark.parametrize(
    "options",
    [
        {"trusted": False},
        {"command": "other"},
        {"exit_code": 0},
        {"denied": True},
        {"invalid": True},
        {"compact": True},
        {"enable": False},
    ],
)
async def test_no_ledger_or_file_scope_if_read_missing_or_unavailable(
    tmp_path, monkeypatch, options
):
    calls, seen, _, _ = await trial(tmp_path, monkeypatch, **options)
    if options.get("denied") or options.get("invalid") or options.get("compact"):
        assert seen == ["handler.py", "other.py", "handler.py"]
    else:
        assert len(seen) <= 2
    assert "1│cost = 7" not in str(calls)
    assert "do_not_send" not in str(calls)
    assert (tmp_path / "handler.py").read_bytes() != b"cost = 4\n"


@pytest.mark.parametrize("size,allow", [(41, True), (57, False), (77, False)])
async def test_repair_view_is_bounded_and_only_complete_receipts_count(
    tmp_path, monkeypatch, size, allow
):
    calls, _, _, _ = await trial(tmp_path, monkeypatch, lines=size)
    assert ("1│cost = 7" in str(calls[2])) is allow
    assert (
        (tmp_path / "handler.py")
        .read_bytes()
        .startswith(b"cost = 4\n" if allow else b"cost = 7\n")
    )
