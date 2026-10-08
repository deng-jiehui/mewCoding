"""StreamRenderer 单测：分段与样式输出。"""

from mewcode.providers.base import Done, TextDelta, ThinkingDelta
from mewcode.tui.renderer import StreamRenderer


def make_renderer():
    calls: list[tuple[str, str | None]] = []
    r = StreamRenderer(emit=lambda text, style=None: calls.append((text, style)))
    return r, calls


def joined(calls) -> str:
    return "".join(t for t, _ in calls)


def test_plain_text_only():
    r, calls = make_renderer()
    r.begin()
    for ev in [TextDelta("你"), TextDelta("好"), Done("stop", None)]:
        r.feed(ev)
    r.end()
    out = joined(calls)
    assert "你好" in out
    assert "thinking" not in out  # 无 thinking 段不打印分隔符


def test_thinking_then_text_has_separators():
    r, calls = make_renderer()
    r.begin()
    for ev in [ThinkingDelta("想"), ThinkingDelta("想"), TextDelta("答"), Done("x", None)]:
        r.feed(ev)
    r.end()
    out = joined(calls)
    assert "╭ thinking" in out
    assert "╰─" in out
    assert out.count("╭") == 1  # thinking 段头只出现一次
    # 顺序：thinking 头 → 想想 → 尾线 → 答
    assert out.index("╭") < out.index("想想") < out.index("╰") < out.index("答")


def test_thinking_fragments_carry_style():
    r, calls = make_renderer()
    r.begin()
    r.feed(ThinkingDelta("想"))
    r.feed(TextDelta("答"))
    styles = {s for t, s in calls if t.strip()}
    assert "thinking" in styles  # thinking 片段带 thinking 样式
    assert ("答", None) in calls  # 正文无样式


def test_text_passthrough_no_reformat():
    r, calls = make_renderer()
    r.begin()
    r.feed(TextDelta("a [b] c"))
    r.end()
    assert "a [b] c" in joined(calls)
