"""AgentLoop 单测：FakeProvider 按剧本喂事件，不碰 HTTP。"""

import asyncio
from pathlib import Path

import pytest

from mewcode.agent.events import (
    AgentDone,
    AgentError,
    RoundStart,
    TextOut,
    ToolCallEnd,
    ToolCallStart,
)
from mewcode.agent.loop import AgentLoop
from mewcode.conversation import Conversation
from mewcode.errors import ProviderError
from mewcode.providers.base import (
    Done,
    Message,
    Provider,
    TextDelta,
    ToolCallDone,
    ToolResultBlock,
    ToolUseBlock,
)
from pydantic import BaseModel

from mewcode.tools.base import Tool, ToolContext, ToolResult
from mewcode.tools.registry import ToolRegistry


class _XParams(BaseModel):
    """带标记参数，便于断言具体哪次调用执行了。"""

    x: int | None = None


class FakeProvider(Provider):
    """按剧本产出 StreamEvent；scripts 元素可为事件或要抛出的异常。"""

    def __init__(self, scripts: list[list]):
        self.scripts = list(scripts)
        self.requests: list[list[Message]] = []

    async def stream(self, messages, *, system=None, tools=None):
        self.requests.append(list(messages))
        evs = self.scripts.pop(0) if self.scripts else [Done("end_turn", None)]
        for ev in evs:
            if isinstance(ev, BaseException):
                raise ev
            yield ev


class ReadT(Tool):
    """read_only 假工具：记录执行时序日志。"""

    name = "read_it"
    read_only = True
    params_model = _XParams

    def __init__(self, log: list | None = None, delay: float = 0.0):
        self._log, self._delay = log, delay

    async def run(self, ctx, **kw):
        if self._log is not None:
            self._log.append(("start", kw.get("x")))
        if self._delay:
            await asyncio.sleep(self._delay)
        if self._log is not None:
            self._log.append(("end", kw.get("x")))
        return ToolResult(f"ok{kw.get('x')}")


class WriteT(Tool):
    """非只读假工具。"""

    name = "write_it"

    async def run(self, ctx, **kw):
        return ToolResult("wrote")


class HangTool(Tool):
    name = "hang"

    async def run(self, ctx, **kw):
        raise asyncio.CancelledError


def ctx():
    return ToolContext(cwd=Path.cwd())


def reg(*tools):
    r = ToolRegistry()
    for t in tools:
        r.register(t)
    return r


def new_conv():
    c = Conversation()
    c.add("user", "go")
    return c


async def drive(loop, conv):
    return [e async for e in loop.run(conv, system="s", tools=[])]


def call(cid, name, **kw):
    return ToolCallDone(cid, name, kw)


# ---- 循环与停止条件 ----


async def test_two_round_completed_and_history():
    provider = FakeProvider([
        [TextDelta("看下"), call("c1", "read_it", x=1), Done("tool_use", {})],
        [TextDelta("读完了"), Done("end_turn", {})],
    ])
    conv = new_conv()
    evs = await drive(AgentLoop(provider, reg(ReadT()), ctx()), conv)

    kinds = [type(e).__name__ for e in evs]
    assert kinds == [
        "RoundStart", "TextOut", "UsageOut",
        "ToolCallStart", "ToolCallEnd",
        "RoundStart", "TextOut", "UsageOut", "AgentDone",
    ]
    assert evs[-1] == AgentDone("completed")

    msgs = conv.messages
    assert msgs[0].role == "user"
    assert isinstance(msgs[1].content, list)  # assistant: text+tool_use
    assert any(isinstance(b, ToolUseBlock) for b in msgs[1].content)
    assert any(isinstance(b, ToolResultBlock) for b in msgs[2].content)
    assert [b.text for b in msgs[3].content] == ["读完了"]


async def test_plain_text_completes_in_one_round():
    provider = FakeProvider([[TextDelta("直接答"), Done("end_turn", {})]])
    evs = await drive(AgentLoop(provider, reg(), ctx()), new_conv())
    assert evs[-1] == AgentDone("completed")
    assert not any(isinstance(e, (ToolCallStart, ToolCallEnd)) for e in evs)


async def test_max_iterations():
    scripts = [[call("c", "read_it"), Done("tool_use", {})]] * 5
    loop = AgentLoop(
        FakeProvider(scripts), reg(ReadT()), ctx(), max_iterations=2
    )
    evs = await drive(loop, new_conv())
    assert evs[-1] == AgentDone("max_iterations")
    assert sum(isinstance(e, RoundStart) for e in evs) == 2


async def test_unknown_tool_streak():
    provider = FakeProvider([
        [call("u1", "nope1"), Done("tool_use", {})],
        [call("u2", "nope2"), Done("tool_use", {})],
    ])
    loop = AgentLoop(provider, reg(ReadT()), ctx(), unknown_tool_limit=2)
    evs = await drive(loop, new_conv())
    assert evs[-1] == AgentDone("unknown_tool")


async def test_unknown_then_known_resets_streak():
    # 第 1 轮全未知（streak=1）→ 第 2 轮正常（streak 归 0）→ 继续
    provider = FakeProvider([
        [call("u1", "nope"), Done("tool_use", {})],
        [call("c1", "read_it"), Done("tool_use", {})],
        [TextDelta("好"), Done("end_turn", {})],
    ])
    loop = AgentLoop(provider, reg(ReadT()), ctx(), unknown_tool_limit=2)
    evs = await drive(loop, new_conv())
    assert evs[-1] == AgentDone("completed")


async def test_cancel_during_stream():
    provider = FakeProvider([[TextDelta("半个"), asyncio.CancelledError()]])
    conv = new_conv()
    evs = await drive(AgentLoop(provider, reg(ReadT()), ctx()), conv)
    assert evs[-1] == AgentDone("cancelled")
    assert len(conv.messages) == 1  # 半截不入历史，无悬空 tool_use


async def test_cancel_during_tool_exec_pads_results():
    provider = FakeProvider([
        [call("c1", "hang"), call("c2", "read_it"), Done("tool_use", {})],
    ])
    conv = new_conv()
    evs = await drive(AgentLoop(provider, reg(HangTool(), ReadT()), ctx()), conv)
    assert evs[-1] == AgentDone("cancelled")
    # 两个调用的结果都补齐（被用户中断），历史无悬空
    results = conv.messages[2].content
    assert len(results) == 2
    assert all(b.is_error and "中断" in b.content for b in results)


async def test_provider_error():
    provider = FakeProvider([[ProviderError("HTTP 500: boom")]])
    evs = await drive(AgentLoop(provider, reg(ReadT()), ctx()), new_conv())
    assert isinstance(evs[-2], AgentError) and evs[-1] == AgentDone("error")


async def test_stream_without_done():
    provider = FakeProvider([[TextDelta("流断了")]])  # 无 Done
    evs = await drive(AgentLoop(provider, reg(ReadT()), ctx()), new_conv())
    assert isinstance(evs[-2], AgentError) and evs[-1] == AgentDone("error")


# ---- 分批执行 ----


async def test_batch_parallel_segments_order_preserved():
    log: list = []
    provider = FakeProvider([[
        call("c1", "read_it", x=1),
        call("c2", "read_it", x=2),
        call("c3", "write_it"),
        call("c4", "read_it", x=3),
        Done("tool_use", {}),
    ], [TextDelta("done"), Done("end_turn", {})]])
    loop = AgentLoop(
        provider, reg(ReadT(log, delay=0.05), WriteT()), ctx()
    )
    evs = await drive(loop, new_conv())

    ends = [e.id for e in evs if isinstance(e, ToolCallEnd)]
    assert ends == ["c1", "c2", "c3", "c4"]  # 结果按调用序，不按完成序

    # 并发证据：c1/c2 的 start 都在它们的 end 之前
    assert log.index(("end", 1)) > log.index(("start", 1))
    assert log.index(("end", 1)) > log.index(("start", 2))
    assert log.index(("end", 2)) > log.index(("start", 2))


# ---- reminder 注入 ----


class ConstReminder:
    """固定文本策略：每轮都注入同一句话。"""

    def __init__(self, text="记住只读"):
        self.text = text

    def reminder_for(self, n):
        return self.text


def _last_msg_texts(msg):
    return [
        getattr(b, "text", "")
        for b in (msg.content if isinstance(msg.content, list) else [msg])
    ]


async def test_reminder_appended_to_last_user_message_copy_only():
    provider = FakeProvider([
        [call("c1", "read_it"), Done("tool_use", {})],
        [TextDelta("done"), Done("end_turn", {})],
    ])
    conv = new_conv()
    loop = AgentLoop(provider, reg(ReadT()), ctx(), reminder=ConstReminder())
    await drive(loop, conv)

    # 第二轮请求的末条 user 消息尾部带 ReminderBlock 文本
    sent = provider.requests[1]
    last_texts = _last_msg_texts(sent[-1])
    assert any(t == "记住只读" for t in last_texts)
    # 原件不被污染：conv 里末条 user 消息不含 reminder
    orig_texts = _last_msg_texts(conv.messages[2])
    assert not any(t == "记住只读" for t in orig_texts)
    # 第一轮请求 messages 也带 reminder（拼进 user 提问）
    assert any(
        t == "记住只读" for t in _last_msg_texts(provider.requests[0][-1])
    )


async def test_no_reminder_messages_unchanged():
    provider = FakeProvider([[TextDelta("x"), Done("end_turn", {})]])
    conv = new_conv()
    await drive(AgentLoop(provider, reg(), ctx()), conv)
    assert provider.requests[0][-1].content == "go"  # 原样 str


async def test_unknown_name_goes_serial_with_error():
    provider = FakeProvider([[
        call("u1", "ghost_tool"),  # 未注册 → is_read_only False → 串行 + 未知工具错误
        call("c1", "read_it", x=1),
        Done("tool_use", {}),
    ], [TextDelta("done"), Done("end_turn", {})]])
    evs = await drive(
        AgentLoop(provider, reg(ReadT()), ctx(), unknown_tool_limit=9), new_conv()
    )
    ends = [e for e in evs if isinstance(e, ToolCallEnd)]
    assert ends[0].result.is_error and "未知工具" in ends[0].result.content
    assert not ends[1].result.is_error
    assert evs[-1] == AgentDone("completed")  # 只一轮未知，streak 未达上限


async def test_cancelled_error_propagates_from_tool():
    with pytest.raises(asyncio.CancelledError):
        await reg(HangTool()).execute(ctx(), "hang", {})


async def test_cancel_provider_closes_stream_and_rerun_gets_new_id():
    entered, closed = asyncio.Event(), asyncio.Event()

    class Streaming(Provider):
        async def stream(self, messages, **kwargs):
            try:
                entered.set()
                await asyncio.Future()
                yield Done("end_turn", {})
            finally:
                closed.set()

    context = ctx()
    task = asyncio.create_task(drive(AgentLoop(Streaming(), reg(), context), new_conv()))
    await entered.wait()
    first = context.run
    task.cancel()
    assert (await task)[-1] == AgentDone("cancelled")
    assert closed.is_set() and first.state == "cancelled"
    await drive(AgentLoop(FakeProvider([]), reg(), context), new_conv())
    assert context.run.run_id != first.run_id and context.run.state == "completed"


async def test_cancel_readonly_batch_joins_both_tools():
    ready = asyncio.Event()
    children = []

    class Waiting(ReadT):
        async def run(self, ctx, **kwargs):
            children.append(asyncio.current_task())
            if len(children) == 2:
                ready.set()
            await asyncio.Future()

    conv = new_conv()
    provider = FakeProvider([[call("a", "read_it"), call("b", "read_it"), Done("tool_use", {})]])
    task = asyncio.create_task(drive(AgentLoop(provider, reg(Waiting()), ctx()), conv))
    await ready.wait()
    task.cancel()
    assert (await task)[-1] == AgentDone("cancelled")
    assert all(child.cancelled() for child in children)
    assert [b.tool_use_id for b in conv.messages[-1].content] == ["a", "b"]


async def test_taskgroup_unexpected_failure_cancels_sibling(monkeypatch):
    started, cleaned = asyncio.Event(), asyncio.Event()
    registry = reg(ReadT())

    async def execute(ctx, name, args):
        if args["x"] == 1:
            await started.wait()
            raise RuntimeError("broken registry")
        try:
            started.set()
            await asyncio.Future()
        finally:
            cleaned.set()

    monkeypatch.setattr(registry, "execute", execute)
    provider = FakeProvider([[call("a", "read_it", x=1), call("b", "read_it", x=2), Done("tool_use", {})]])
    with pytest.raises(ExceptionGroup, match="TaskGroup"):
        await drive(AgentLoop(provider, registry, ctx()), new_conv())
    assert cleaned.is_set()


async def test_readonly_tool_error_does_not_cancel_sibling():
    provider = FakeProvider([[call("a", "read_it", x="invalid"), call("b", "read_it", x=2), Done("tool_use", {})]])
    events = await drive(AgentLoop(provider, reg(ReadT()), ctx()), new_conv())
    results = [ev.result for ev in events if isinstance(ev, ToolCallEnd)]
    assert results[0].is_error and results[1].content == "ok2"


async def test_cancel_during_permission_request_closes_future(tmp_path):
    from mewcode.permission.engine import PermissionEngine

    pending = asyncio.get_running_loop().create_future()
    requested = asyncio.Event()

    def ask(name, detail):
        requested.set()
        return pending

    context = ToolContext(tmp_path, permission=PermissionEngine(tmp_path), permission_ask=ask)
    provider = FakeProvider([[call("a", "write_it"), Done("tool_use", {})]])
    conv = new_conv()
    task = asyncio.create_task(drive(AgentLoop(provider, reg(WriteT()), context), conv))
    await asyncio.wait_for(requested.wait(), 2)
    task.cancel()
    assert (await task)[-1] == AgentDone("cancelled")
    assert pending.cancelled() and conv.messages[-1].content[0].is_error
