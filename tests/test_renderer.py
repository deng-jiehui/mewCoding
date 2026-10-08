"""StreamRenderer 单测：分段与样式输出。"""

import io

from rich.console import Console

from mewcode.providers.base import Done, TextDelta, ThinkingDelta
from mewcode.tui.renderer import StreamRenderer


def make_renderer():
    buf = io.StringIO()
    console = Console(file=buf, force_terminal=False, width=80)
    return StreamRenderer(console), buf


def test_plain_text_only():
    r, buf = make_renderer()
    r.begin()
    for ev in [TextDelta("你"), TextDelta("好"), Done("stop", None)]:
        r.feed(ev)
    r.end()
    out = buf.getvalue()
    assert "你好" in out
    assert "thinking" not in out  # 无 thinking 段不打印分隔符


def test_thinking_then_text_has_separators():
    r, buf = make_renderer()
    r.begin()
    for ev in [ThinkingDelta("想"), ThinkingDelta("想"), TextDelta("答"), Done("x", None)]:
        r.feed(ev)
    r.end()
    out = buf.getvalue()
    assert "╭ thinking" in out  # thinking 段头只出现一次
    assert "╰─" in out
    assert out.count("╭") == 1
    # 顺序：thinking 头 → 想想 → 尾线 → 答
    assert out.index("╭") < out.index("想想") < out.index("╰") < out.index("答")


def test_markdown_brackets_not_interpreted():
    r, buf = make_renderer()
    r.begin()
    r.feed(TextDelta("a [b] c"))
    r.end()
    assert "[b]" in buf.getvalue()
