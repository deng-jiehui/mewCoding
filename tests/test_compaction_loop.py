"""压缩 × AgentLoop 集成：overflow 重试、视图存盘、snip 贯通、usage 锚定。"""

import pytest

from mewcode.agent.events import AgentDone, Compacted
from mewcode.agent.loop import AgentLoop
from mewcode.compaction import Compactor, is_overflow_error
from mewcode.conversation import Conversation
from mewcode.errors import ProviderError
from mewcode.providers.base import (
    Done,
    Message,
    Provider,
    TextDelta,
    ToolResultBlock,
)
from mewcode.tools.base import ToolContext
from mewcode.tools.registry import ToolRegistry

WINDOW = 200_000


class FakeProvider(Provider):
    def __init__(self, scripts):
        self.scripts = list(scripts)
        self.requests = []

    async def stream(self, messages, *, system=None, tools=None):
        self.requests.append(list(messages))
        for ev in self.scripts.pop(0) if self.scripts else [Done("x", None)]:
            if isinstance(ev, BaseException):
                raise ev
            yield ev


def conv_with_tr(n_big=3, size=20_000):
    """含 n_big 条大工具结果消息的会话。"""
    c = Conversation()
    c.add("user", "go")
    for i in range(n_big):
        c.add_tool_results([ToolResultBlock(f"t{i}", "x" * size)])
    return c


async def drive(loop, conv):
    return [ev async for ev in loop.run(conv, system="s", tools=[])]


def compactor(tmp_path, window=WINDOW):
    return Compactor(tmp_path, "anthropic", window, 8192)


def make_loop(provider, comp):
    return AgentLoop(
        provider, ToolRegistry(), ToolContext(cwd=None), compactor=comp
    )


class TestOverflowError:
    def test_detect(self):
        assert is_overflow_error(ProviderError("prompt is too long"))
        assert is_overflow_error(ProviderError("context length exceeded"))
        assert is_overflow_error(ProviderError("maximum context tokens"))
        assert not is_overflow_error(ProviderError("rate limit 429"))


@pytest.mark.asyncio
class TestLoopIntegration:
    async def test_overflow_retry_once(self, tmp_path):
        """prompt_too_long → Compacted retry → 第二次成功。"""
        provider = FakeProvider([
            [ProviderError("prompt is too long")],
            [TextDelta("ok"), Done("end_turn", None)],
        ])
        conv = Conversation()
        conv.add("user", "go")
        evs = await drive(make_loop(provider, compactor(tmp_path)), conv)
        kinds = [e.kind for e in evs if isinstance(e, Compacted)]
        assert "retry" in kinds
        assert evs[-1] == AgentDone("completed")
        assert len(provider.requests) == 2

    async def test_overflow_retry_only_once(self, tmp_path):
        """连续超限 → 只重试一次，第二次报错结束。"""
        provider = FakeProvider([
            [ProviderError("prompt too long")],
            [ProviderError("prompt too long")],
            [TextDelta("不该到达"), Done("x", None)],
        ])
        conv = Conversation()
        conv.add("user", "go")
        evs = await drive(make_loop(provider, compactor(tmp_path)), conv)
        assert len(provider.requests) == 2
        assert evs[-1] == AgentDone("error")

    async def test_non_overflow_no_retry(self, tmp_path):
        provider = FakeProvider([[ProviderError("rate limit 429")]])
        conv = Conversation()
        conv.add("user", "go")
        evs = await drive(make_loop(provider, compactor(tmp_path)), conv)
        assert len(provider.requests) == 1
        assert evs[-1] == AgentDone("error")

    async def test_offload_in_view_not_history(self, tmp_path):
        """高 est 下大结果在发送视图被替换，conv 原文不动。"""
        comp = compactor(tmp_path)
        # 注入锚点让 est 越过 50% 激活门但低于摘要阈值
        comp.estimator.observe({"input_tokens": 150_000}, 0)
        provider = FakeProvider([[TextDelta("ok"), Done("end_turn", {})]])
        conv = conv_with_tr(3)
        evs = await drive(make_loop(provider, comp), conv)

        sent = provider.requests[0]
        tr_msgs = [
            m for m in sent
            if isinstance(m.content, list)
            and any(isinstance(b, ToolResultBlock) for b in m.content)
        ]
        # 倒数 2 条豁免 → 仅第 1 条被替换
        assert "已存盘" in tr_msgs[0].content[0].content
        assert tr_msgs[1].content[0].content == "x" * 20_000
        # conv 原文不动
        orig = conv.messages[1].content[0].content
        assert orig == "x" * 20_000
        assert (tmp_path / ".mewcode/tool-results/t0.txt").exists()
        assert any(
            isinstance(e, Compacted) and e.kind == "offload" for e in evs
        )

    async def test_summary_then_snip_path(self, tmp_path):
        """窗口极小 → 摘要失败后 snip；必保留内容仍超预算则停止。"""
        provider = FakeProvider([
            [ProviderError("摘要挂了")],
            [TextDelta("ok"), Done("end_turn", None)],
        ])
        # 前段 [go, tr, tr] 被 snip；尾部 5 条普通消息保留
        conv = Conversation()
        conv.add("user", "go")
        for i in range(2):
            conv.add_tool_results([ToolResultBlock(f"t{i}", "x" * 8_000)])
        for _ in range(5):
            conv.add("user", "y" * 8_000)
        comp = compactor(tmp_path, window=400)  # 阈值恒负 → 必压缩
        evs = await drive(make_loop(provider, comp), conv)
        kinds = [e.kind for e in evs if isinstance(e, Compacted)]
        assert "snip" in kinds
        assert evs[-1] == AgentDone("error")
        assert "blocked" in kinds
        first = conv.messages[0].content[0].text
        assert "未生成摘要" in first

    async def test_stops_when_required_history_still_exceeds_budget(self, tmp_path):
        provider = FakeProvider([[ProviderError("摘要挂了")]])
        conv = Conversation()
        conv.add("user", "go")
        for _ in range(7):
            conv.add("user", "x" * 8_000)
        comp = compactor(tmp_path, window=400)

        evs = await drive(make_loop(provider, comp), conv)

        assert evs[-1] == AgentDone("error")
        assert any(
            isinstance(event, Compacted) and event.kind == "blocked"
            for event in evs
        )
        assert len(provider.requests) == 1

    async def test_usage_anchor_observed(self, tmp_path):
        provider = FakeProvider([[
            TextDelta("ok"),
            Done("end_turn", {"input_tokens": 777}),
        ]])
        conv = Conversation()
        conv.add("user", "go")
        comp = compactor(tmp_path)
        await drive(make_loop(provider, comp), conv)
        assert comp.estimator.anchor_tokens == 777
        assert comp.estimator.anchor_len == 1
