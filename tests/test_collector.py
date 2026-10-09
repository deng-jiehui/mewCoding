"""StreamCollector 单测：事件映射 + 累积状态。"""

from mewcode.agent.collector import StreamCollector
from mewcode.agent.events import (
    TextOut,
    ThinkOut,
    UsageOut,
)
from mewcode.providers.base import (
    Done,
    TextDelta,
    ThinkingDelta,
    ToolCallDone,
)


def test_feed_maps_and_accumulates():
    c = StreamCollector()
    outs = [
        c.feed(e)
        for e in [
            ThinkingDelta("t"),
            TextDelta("a"),
            TextDelta("b"),
            ToolCallDone("id1", "read_file", {"path": "x"}),
            Done("tool_use", {"in": 1}),
        ]
    ]
    assert outs == [
        ThinkOut("t"),
        TextOut("a"),
        TextOut("b"),
        None,  # ToolCallDone 只入 calls，不产出 UI 事件
        UsageOut({"in": 1}),
    ]
    assert c.parts == ["a", "b"]
    assert c.text == "ab"
    assert len(c.calls) == 1
    assert c.done and c.stop_reason == "tool_use" and c.usage == {"in": 1}


def test_no_done_means_incomplete():
    c = StreamCollector()
    c.feed(TextDelta("x"))
    assert not c.done and c.stop_reason is None
