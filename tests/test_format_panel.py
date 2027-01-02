from itertools import product

import pytest

from mewcode.training.edits import parse_edit
from scripts.own_eval.format_panel import check_repos, compile_edit, render
from scripts.own_eval.pilot import apply


VIEW = {"src/m.py": "def sub(a, b):\n    return a + b\n"}
SCOPE = {"src/m.py"}
TEXT = dict(path="src/m.py", old_string="    return a + b\n", new_string="    return a - b\n")
RANGE = dict(path="src/m.py", first=2, last=2, new_string=TEXT["new_string"])


def test_compare_same_action_and_runtime_result():
    text = compile_edit(VIEW, VIEW, SCOPE, TEXT, ranges=False)
    span = compile_edit(VIEW, VIEW, SCOPE, RANGE, ranges=True)
    assert text == span and parse_edit(span) == TEXT
    state = {"src/m.py": VIEW["src/m.py"].encode()}
    status, changed = apply(state, VIEW, dict(text=span, truncated=False))
    assert status == "applied" and changed["src/m.py"] == b"def sub(a, b):\n    return a - b\n"


@pytest.mark.parametrize("ranges,fields", [
    (False, dict(TEXT, old_string="    return a + b")),
    (False, dict(TEXT, old_string=TEXT["old_string"] + "more")),
    (True, dict(RANGE, first=True)), (True, dict(RANGE, last=3)),
    (True, dict(RANGE, path="other.py")), (True, dict(RANGE, extra=1)),
    (True, dict(RANGE, new_string=TEXT["old_string"])),
])
def test_refuse_unauthorized_noop_or_unrepresentable_edits(ranges, fields):
    with pytest.raises(ValueError):
        compile_edit(VIEW, VIEW, SCOPE, fields, ranges=ranges)


@pytest.mark.parametrize("ranges,args", [(True, RANGE), (False, TEXT)])
def test_identical_scope_checks(ranges, args):
    for state, writable in [(VIEW, set()), ({"src/m.py": "stale"}, SCOPE),
                            ({"src/m.py": VIEW["src/m.py"] + TEXT["old_string"]}, SCOPE)]:
        with pytest.raises(ValueError):
            compile_edit(VIEW, state, writable, args, ranges=ranges)


def test_equal_view_and_balanced_instructions():
    class Recorder:
        def apply_chat_template(self, messages, tools, **options):
            return messages[0]["content"], messages[1]["content"], tools[0]["function"], options

    samples = [render(Recorder(), "issue", VIEW, ranges=r, minimal=m) for r, m in product((False, True), repeat=2)]
    assert len({x[1] for x in samples}) == 1 and "2|    return" in samples[0][1]
    assert samples[0][0] == samples[2][0] != samples[1][0] == samples[3][0]
    assert samples[0][2] == samples[1][2] != samples[2][2] == samples[3][2]
    assert all(not x[3]["enable_thinking"] and "read_file" not in str(x[2]) for x in samples)


def test_block_full_index_and_aliases_before_sampling():
    with pytest.raises(ValueError):
        check_repos(["another__python-json-logger.abc"], {"pythonjsonlogger"})
    with pytest.raises(ValueError):
        check_repos(["A__lib_a.01", "B__Lib-A.02"], set())
