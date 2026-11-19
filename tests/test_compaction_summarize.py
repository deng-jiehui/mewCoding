"""第二层压缩测试：分割点、摘要调用、边界重建、熔断、snip、文件恢复。"""

import pytest

from mewcode.compaction.estimate import CHARS_PER_TOKEN, TokenEstimator
from mewcode.compaction.offload import Offloader
from mewcode.compaction.summarize import (
    TAIL_MIN_MSGS,
    TAIL_TOKENS,
    Summarizer,
    recent_read_files,
    render_for_summary,
    split_point,
)
from mewcode.conversation import Conversation
from mewcode.errors import ProviderError
from mewcode.providers.base import (
    Done,
    Message,
    Provider,
    ReminderBlock,
    TextBlock,
    TextDelta,
    ToolResultBlock,
    ToolUseBlock,
)

WINDOW = 200_000


def txt(role, n):
    """n 字符的文本消息。"""
    return Message(role, "y" * n)


def big_tail(n=5):
    """尾部长消息，保证 split 停在靠前位置。"""
    return [txt("user", (TAIL_TOKENS // n + 10) * CHARS_PER_TOKEN)
            for _ in range(n)]


class FakeProvider(Provider):
    def __init__(self, scripts):
        self.scripts = list(scripts)
        self.calls = 0

    async def stream(self, messages, *, system=None, tools=None):
        self.calls += 1
        script = self.scripts.pop(0) if self.scripts else [Done("x", None)]
        for ev in script:
            if isinstance(ev, BaseException):
                raise ev
            yield ev


def make_conv(msgs):
    c = Conversation()
    for m in msgs:
        c._messages.append(m)
    return c


def make_parts(tmp_path):
    return (
        Summarizer(tmp_path),
        Offloader(tmp_path),
        TokenEstimator("anthropic", WINDOW, 8192),
        tmp_path,
    )


class TestSplitPoint:
    def test_tail_min_msgs(self):
        msgs = [txt("user", 30)] * 10
        i = split_point(msgs)
        assert len(msgs) - i >= TAIL_MIN_MSGS

    def test_tail_tokens(self):
        msgs = [txt("user", 30)] * 3 + big_tail(5)
        i = split_point(msgs)
        assert i == 3  # 尾部 5 条大消息凑够 TAIL_TOKENS

    def test_pair_protection(self):
        """切点落在 tool_result 上 → 前移带上对应 assistant。"""
        tail = big_tail(4)  # 4 条大消息 + result + use = 6 条
        msgs = (
            [txt("user", 30)]
            + [Message("assistant", [ToolUseBlock("t1", "read_file", {})])]
            + [Message("user", [ToolResultBlock("t1", "r" * 100)])]
            + tail
        )
        i = split_point(msgs)
        # 首条保留消息不得是含 ToolResultBlock 的
        first = msgs[i]
        assert not (
            isinstance(first.content, list)
            and any(isinstance(b, ToolResultBlock) for b in first.content)
        )


class TestRender:
    def test_existing_summary_reminder_is_input_to_next_compaction(self):
        msgs = [
            Message(
                "user",
                [ReminderBlock(
                    "<context-snapshot>旧合同</context-snapshot>"
                )],
            )
        ]

        out = render_for_summary(msgs, set())

        assert "旧合同" in out

    def test_marked_offload_id(self):
        msgs = [Message("user", [ToolResultBlock("t/9", "x" * 50)])]
        out = render_for_summary(msgs, {"t/9"})
        assert "已存盘至 .mewcode/tool-results/t_9.txt" in out

    def test_render_cap(self):
        msgs = [txt("user", 200_000)]
        out = render_for_summary(msgs, set())
        assert "省略" in out and len(out) < 200_000


class TestRecentFiles:
    def test_dedup_and_limit(self):
        calls = [
            Message("assistant", [ToolUseBlock(f"c{i}", "read_file",
                                             {"path": f"f{i}"})])
            for i in range(8)
        ]
        paths = recent_read_files(calls)
        assert paths == ["f7", "f6", "f5", "f4", "f3"]  # 最近 5 个

    def test_ignores_other_tools(self):
        calls = [
            Message("assistant", [ToolUseBlock("c", "run_command",
                                             {"cmd": "ls"})])
        ]
        assert recent_read_files(calls) == []


@pytest.mark.asyncio
class TestCompact:
    async def test_summary_rebuilds_history(self, tmp_path):
        s, off, est, _ = make_parts(tmp_path)
        msgs = [txt("user", 30)] + big_tail(5)
        conv = make_conv(msgs)
        provider = FakeProvider([[
            TextDelta("<analysis>草稿</analysis><summary>要点：修 bug</summary>"),
            Done("end_turn", None),
        ]])
        kind = await s.compact(conv, provider, off, est)
        assert kind == "summary"
        new = conv.messages
        assert len(new) == 1 + 5  # 边界 + 保留段
        boundary = new[0].content[0].text
        assert "要点：修 bug" in boundary and "压缩边界" in boundary
        assert "草稿" not in "".join(
            b.text for m in new for b in (m.content if isinstance(m.content, list) else [])
            if isinstance(b, TextBlock) or isinstance(b, ReminderBlock)
        )
        assert s.last_compact_len == len(new)

    async def test_summary_forgets_ledger(self, tmp_path):
        s, off, est, _ = make_parts(tmp_path)
        off.state.replacements["gone"] = "预览"
        off.state.seen_ids.add("gone")
        msgs = [
            Message("user", [ToolResultBlock("gone", "z" * 50)]),
        ] + big_tail(5)
        conv = make_conv(msgs)
        provider = FakeProvider([[
            TextDelta("<summary>s</summary>"), Done("x", None),
        ]])
        await s.compact(conv, provider, off, est)
        assert "gone" not in off.state.replacements
        assert "gone" not in off.state.seen_ids

    async def test_analysis_dropped(self, tmp_path):
        """无 <summary> 标签 → 剥 <analysis> 取全文兜底（spec FR-3）。"""
        s, off, est, _ = make_parts(tmp_path)
        conv = make_conv([txt("user", 30)] + big_tail(5))
        provider = FakeProvider([[
            TextDelta("<analysis>不该出现</analysis>无标签正文"),
            Done("x", None),
        ]])
        kind = await s.compact(conv, provider, off, est)
        assert kind == "summary"
        boundary = conv.messages[0].content[0].text
        assert "无标签正文" in boundary and "不该出现" not in boundary

    async def test_breaker_after_3_failures(self, tmp_path):
        s, off, est, _ = make_parts(tmp_path)
        conv = make_conv([txt("user", 30)] + big_tail(5))
        provider = FakeProvider([
            [ProviderError("炸")],
            [ProviderError("炸")],
            [ProviderError("炸")],
        ])
        for _ in range(3):
            conv2 = make_conv([txt("user", 30)] + big_tail(5))
            await s.compact(conv2, provider, off, est)
        assert s.breaker_open and s.failures == 3
        calls_before = provider.calls
        conv3 = make_conv([txt("user", 30)] + big_tail(5))
        kind = await s.compact(conv3, provider, off, est)  # auto：直走 snip
        assert kind == "snip" and provider.calls == calls_before

    async def test_hysteresis_skips(self, tmp_path):
        s, off, est, _ = make_parts(tmp_path)
        conv = make_conv([txt("user", 30)] + big_tail(5))
        provider = FakeProvider([[
            TextDelta("<summary>s</summary>"), Done("x", None),
        ]])
        await s.compact(conv, provider, off, est)
        conv.add("user", "新增一条")
        kind = await s.compact(conv, provider, off, est)
        assert kind == "skip"  # 新增 <5 条，迟滞跳过
        assert provider.calls == 1

    async def test_snip_inserts_honest_boundary(self, tmp_path):
        s, off, est, _ = make_parts(tmp_path)
        conv = make_conv([txt("user", 30)] + big_tail(5))
        provider = FakeProvider([[ProviderError("挂")]])
        kind = await s.compact(conv, provider, off, est)
        assert kind == "snip"
        first = conv.messages[0].content[0].text
        assert "未生成摘要" in first
        assert "y" * 30 in first
        assert len(conv.messages) == 1 + 5

    async def test_snip_keeps_previous_context_snapshot(self, tmp_path):
        s, off, est, _ = make_parts(tmp_path)
        conv = make_conv(
            [Message(
                "user",
                [ReminderBlock(
                    "<context-snapshot through-message=\"msg-1\">"
                    "旧合同</context-snapshot>"
                )],
            )] + big_tail(5)
        )
        provider = FakeProvider([[ProviderError("摘要挂了")]])

        await s.compact(conv, provider, off, est)

        assert "旧合同" in conv.messages[0].content[0].text

    async def test_files_restored_current_content(self, tmp_path):
        s, off, est, _ = make_parts(tmp_path)
        f = tmp_path / "code.py"
        f.write_text("当前内容 v2", encoding="utf-8")
        old = [
            Message("assistant", [ToolUseBlock(
                "c1", "read_file", {"path": str(f)})]),
            Message("user", [ToolResultBlock("c1", "旧快照 v1")]),
            txt("user", 30),
        ]
        conv = make_conv(old + big_tail(5))
        provider = FakeProvider([[
            TextDelta("<summary>s</summary>"), Done("x", None),
        ]])
        await s.compact(conv, provider, off, est)
        msgs = conv.messages
        assert len(msgs) == 2 + 5  # 边界 + 文件恢复 + 保留
        files_text = msgs[1].content[0].text
        assert "当前内容 v2" in files_text
        assert "旧快照" not in files_text
