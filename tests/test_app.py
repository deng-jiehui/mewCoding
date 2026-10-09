"""app.py 展示辅助函数单测。"""

from mewcode.tui.app import _fmt_tokens, _usage_line


def test_fmt_tokens():
    assert _fmt_tokens(None) == "?"
    assert _fmt_tokens(340) == "340"
    assert _fmt_tokens(1200) == "1.2k"
    assert _fmt_tokens(8700) == "8.7k"


def test_usage_line_full():
    line = _usage_line({
        "input_tokens": 1200,
        "output_tokens": 340,
        "cache_read_input_tokens": 8700,
        "cache_creation_input_tokens": 500,
    })
    assert "in 1.2k" in line and "out 340" in line
    assert "cache_read 8.7k" in line and "cache_write 500" in line


def test_usage_line_omits_missing_fields():
    line = _usage_line({"input_tokens": 100, "output_tokens": 5})
    assert "cache" not in line
    assert _usage_line(None) == "in ? · out ?"
