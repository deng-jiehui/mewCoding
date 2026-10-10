"""第一层压缩测试：估算、视图组装、决策冻结、激活门、聚合判定。"""

from pathlib import Path

import pytest

from mewcode.compaction.estimate import (
    CHARS_PER_TOKEN,
    TokenEstimator,
    est_messages,
)
from mewcode.compaction.offload import (
    ACTIVATE_RATIO,
    OFFLOAD_SINGLE,
    OFFLOAD_TOTAL,
    Offloader,
)
from mewcode.providers.base import Message, TextBlock, ToolResultBlock

BIG = (OFFLOAD_SINGLE + 100) * CHARS_PER_TOKEN  # 字符数，est 必超单块阈值
WINDOW = 200_000
OVER = int(WINDOW * ACTIVATE_RATIO) + 1


def tr(tid, n):
    return Message("user", [ToolResultBlock(tid, "x" * n)])


def tail_exempt(n_msgs=2):
    """末尾补豁免消息，避免被测块落入豁免区。"""
    return [
        Message("user", [ToolResultBlock(f"tail{i}", "y" * 50)])
        for i in range(n_msgs)
    ]


class TestEstimator:
    def test_no_anchor_full_est(self):
        e = TokenEstimator("anthropic", WINDOW, 8192)
        msgs = [tr("a", 300), tr("b", 600)]
        assert e.estimate(msgs) == est_messages(msgs)

    def test_anchor_then_delta(self):
        e = TokenEstimator("anthropic", WINDOW, 8192)
        e.observe(
            {
                "input_tokens": 1000,
                "cache_read_input_tokens": 200,
                "cache_creation_input_tokens": 100,
            },
            msg_count=1,
        )
        msgs = [tr("a", 900), tr("b", 300)]
        assert e.estimate(msgs) == 1300 + est_messages(msgs[1:])

    def test_openai_no_double_count_cache(self):
        e = TokenEstimator("openai", WINDOW, 8192)
        e.observe({"input_tokens": 500, "cache_read_input_tokens": 300}, 0)
        assert e.anchor_tokens == 500  # cached 是子集，不加

    def test_needs_compact(self):
        e = TokenEstimator("anthropic", WINDOW, 8192)
        assert e.needs_compact(WINDOW - 8192 - 13_000, 13_000)
        assert not e.needs_compact(WINDOW - 8192 - 13_001, 13_000)

    def test_reset_anchor(self):
        e = TokenEstimator("anthropic", WINDOW, 8192)
        e.observe({"input_tokens": 9}, 5)
        e.reset_anchor()
        assert e.anchor_tokens is None


class TestActivationGate:
    def test_under_gate_no_eval(self, tmp_path):
        off = Offloader(tmp_path)
        msgs = [tr("a", BIG)] + tail_exempt()
        view = off.apply_view(msgs, est_total=1, context_window=WINDOW)
        assert view[0].content[0].content == "x" * BIG  # 原文
        assert not off.state.seen_ids and not off.state.replacements

    def test_over_gate_offloads(self, tmp_path):
        off = Offloader(tmp_path)
        msgs = [tr("a", BIG)] + tail_exempt()
        view = off.apply_view(msgs, est_total=OVER, context_window=WINDOW)
        preview = view[0].content[0].content
        assert "已存盘" in preview and "x" * 200 in preview
        assert (tmp_path / ".mewcode/tool-results/a.txt").exists()


class TestFreeze:
    def test_preview_str_object_reused(self, tmp_path):
        off = Offloader(tmp_path)
        msgs = [tr("a", BIG)] + tail_exempt()
        v1 = off.apply_view(msgs, OVER, WINDOW)
        p1 = v1[0].content[0].content
        # 第二轮：同一 str 对象复用（不重新构造）
        v2 = off.apply_view(msgs, OVER, WINDOW)
        p2 = v2[0].content[0].content
        assert p1 == p2
        assert off.state.replacements["a"] is p1

    def test_keep_never_flips(self, tmp_path):
        off = Offloader(tmp_path)
        small = tr("a", 500)
        msgs = [small] + tail_exempt()
        off.apply_view(msgs, OVER, WINDOW)  # 判定"保留"→ seen
        assert "a" in off.state.seen_ids
        # 第二轮压力更大（模拟）：仍保留，永不翻转
        view = off.apply_view(msgs, OVER * 2, WINDOW)
        assert view[0].content[0].content == "x" * 500
        assert "a" not in off.state.replacements

    def test_failed_write_not_recorded(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            Path, "write_text", lambda *a, **k: (_ for _ in ()).throw(OSError())
        )
        off = Offloader(tmp_path)
        msgs = [tr("a", BIG)] + tail_exempt()
        view = off.apply_view(msgs, OVER, WINDOW)
        assert view[0].content[0].content == "x" * BIG  # 原文保留
        assert "a" not in off.state.seen_ids
        assert "a" not in off.state.replacements


class TestAggregate:
    def test_medium_blocks_offloaded_by_total(self, tmp_path):
        """3 块各 15KB（单块不超限）合计 45KB → 最大先存直至 <40KB。"""
        off = Offloader(tmp_path)
        msg = Message(
            "user",
            [
                ToolResultBlock("s1", "a" * 15_000),
                ToolResultBlock("s2", "b" * 15_000),
                ToolResultBlock("s3", "c" * 15_000),
            ],
        )
        msgs = [msg] + tail_exempt()
        view = off.apply_view(msgs, OVER, WINDOW)
        contents = [b.content for b in view[0].content]
        replaced = [c for c in contents if "已存盘" in c]
        assert len(replaced) == 1  # 最大 1 块存盘后 30KB < 40KB
        assert "a" * 15_000 not in contents  # s1 最大先中

    def test_seen_skips_aggregate_budget(self, tmp_path):
        """已判定保留的块不再计入聚合预算。"""
        off = Offloader(tmp_path)
        msg = Message(
            "user",
            [ToolResultBlock("s1", "a" * 15_000)],
        )
        # 第一轮：s1 判定保留
        off.apply_view([msg] + tail_exempt(), OVER, WINDOW)
        # 第二轮：追加 s2/s3 各 15KB——s1 不计入预算 → s2+s3=30KB<40K 无需替换
        msg2 = Message(
            "user",
            [ToolResultBlock("s2", "b" * 15_000),
             ToolResultBlock("s3", "c" * 15_000)],
        )
        msgs = [msg, msg2] + tail_exempt()
        view = off.apply_view(msgs, OVER, WINDOW)
        assert "已存盘" not in view[1].content[0].content


class TestExemptTail:
    def test_last_two_tr_msgs_exempt(self, tmp_path):
        off = Offloader(tmp_path)
        msgs = [tr("old", BIG), tr("m1", BIG), tr("m2", BIG)]
        view = off.apply_view(msgs, OVER, WINDOW)
        assert "已存盘" in view[0].content[0].content      # old 被替
        assert view[1].content[0].content == "x" * BIG   # m1 豁免
        assert view[2].content[0].content == "x" * BIG   # m2 豁免

    def test_forget_clears_ledger(self, tmp_path):
        off = Offloader(tmp_path)
        msgs = [tr("a", BIG)] + tail_exempt()
        off.apply_view(msgs, OVER, WINDOW)
        off.forget({"a"})
        assert "a" not in off.state.seen_ids
        assert "a" not in off.state.replacements
