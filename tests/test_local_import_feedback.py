"""跨文件提醒只使用本轮模型刚提交的代码，不从磁盘或别的任务寻找符号。"""

import pytest

from mewcode.agent.progress import TurnProgress
from mewcode.providers.base import ToolCallDone
from mewcode.tools import ToolResult
from mewcode.tools.diagnostics import failure_hint

LEFT = "from helpers import transform\n\ndef apply(item):\n    return transform(item)\n"
RIGHT = "def transform(data):\n    return apply(data)\n"


def edit(name, body, *, first=1):
    return ToolCallDone(
        name,
        "edit_file",
        {
            "path": name,
            "start_line": first,
            "end_line": 8,
            "new_string": body,
        },
    )


def observe(progress, *calls, ok=True, verified=True):
    results = {c.id: ToolResult("done", is_error=not ok) for c in calls}
    progress.observe(list(calls), results, track_links=verified)
    return progress.hint(True, 4)


@pytest.mark.parametrize("imported", [False, True])
def test_consecutive_python_edits_can_warn_before_adding_a_reverse_import(imported):
    progress = TurnProgress()
    assert not observe(progress, edit("bridge.py", LEFT))
    other = ("from bridge import apply\n" if imported else "") + RIGHT
    hint = observe(progress, edit("helpers.py", other))
    assert "循环导入" in hint and "回调" in hint
    for name in ("bridge", "helpers", "apply", "transform"):
        assert name not in hint
    assert "循环导入" not in observe(
        progress, ToolCallDone("read", "read_file", {"path": "helpers.py"})
    )


@pytest.mark.parametrize(
    ("path", "source", "first", "ok", "verified"),
    [
        ("helpers.py", RIGHT, 1, False, True),
        ("helpers.py", RIGHT, 1, True, False),
        ("helpers.py", RIGHT, 3, True, True),
        (
            "helpers.py",
            "def transform(data, apply):\n    return apply(data)",
            1,
            True,
            True,
        ),
        (
            "helpers.py",
            "def transform(data):\n    from bridge import apply\n    return apply(data)",
            1,
            True,
            True,
        ),
        ("helpers.py", "def transform(data):\n    return other(data)", 1, True, True),
        ("helpers.py", "def transform(data):", 1, True, True),
        ("helpers.py", "x = 'from bridge import apply'", 1, True, True),
        ("other.py", RIGHT, 1, True, True),
        ("sub/helpers.py", RIGHT, 1, True, True),
        ("../helpers.py", RIGHT, 1, True, True),
    ],
)
def test_ambiguous_untrusted_or_unsuccessful_edits_do_not_trigger(
    path, source, first, ok, verified
):
    state = TurnProgress()
    observe(state, edit("bridge.py", LEFT), ok=ok, verified=verified)
    assert "循环导入" not in observe(
        state, edit(path, source, first=first), verified=verified
    )


def test_unrelated_commands_expire_dependency_hint():
    state = TurnProgress()
    observe(state, edit("bridge.py", LEFT))
    observe(state, ToolCallDone("c", "run_command", {"command": "build"}))
    assert "循环导入" not in observe(state, edit("helpers.py", RIGHT))


def test_circular_import_exception_guidance_has_no_trace_text():
    detail = (
        "ImportError: cannot import name 'secret' from partially initialized module 'private' "
        "(most likely due to a circular import) (/work/tmp123/module.py)"
    )
    hint = failure_hint(detail)
    assert "循环导入" in hint
    assert not any(term in hint for term in ("secret", "private", "/work"))
    assert "循环导入" not in failure_hint(
        "ImportError: cannot import name 'other' from module"
    )
