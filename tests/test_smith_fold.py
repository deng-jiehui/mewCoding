import json

import pytest

from mewcode.training.edits import parse_edit
from scripts.smith_fold import Unsupported, check_tool, compile_leg, contexts, fold, unique


@pytest.mark.parametrize(("old", "new"), [
    ("alpha", "beta"), ("x", "xy"), ("abcd", "zabcd"), ("abc", ""),
    ("aaaa", "aaa"), ("aaa", "aaaa"), ("a\r\nb", "a\r\nz"), ("中文", "中文注释"),
])
def test_fold_roundtrip_unique_even_with_overlaps(old, new):
    removed, added = fold(old, new)
    assert unique(old, removed)
    assert old.replace(removed, added, 1).encode() == new.encode()


def test_two_chains_preserve_both_states_and_untouched_files():
    files = {"x.py": "x = 1\r\ny = 2\r\n", "backup/x.py": "x = 1\n"}
    edits = [("x.py", "1", "10"), ("x.py", "2", "20")]
    prior, action, old = compile_leg(files, edits, "x.py")
    assert prior == {**files, "x.py": "x = 10\r\ny = 20\r\n"}
    assert parse_edit(action)["path"] == "x.py"
    assert check_tool(files, prior, "x.py", {"x.py": files["x.py"]}, action, old)
    end, fix, old2 = compile_leg(prior, [("x.py", "10", "0"), ("x.py", "20", "1")], "x.py")
    assert end["x.py"].encode() == b"x = 0\r\ny = 1\r\n"
    assert check_tool(prior, end, "x.py", {"x.py": prior["x.py"]}, fix, old2)
    assert not check_tool(prior, end, "x.py", {"backup/x.py": prior["x.py"]}, fix, old2)
    with pytest.raises(ValueError, match="Unexpected tool state"):
        check_tool(prior, dict(end, extra="changed"), "x.py", prior, fix, old2)


@pytest.mark.parametrize("name", ["../a.py", "/a.py", "tests/a.py", "a_test.py", "setup.py"])
def test_ineligible_names(name):
    with pytest.raises(Unsupported):
        compile_leg({name: "a"}, [(name, "a", "b")], name)


def test_ambiguous_noop_cross_file_and_mixed_newline_rejected():
    for text, edits in [
        ("aaa", [("a.py", "aa", "b")]),
        ("foo", [("a.py", "foo", "bar"), ("a.py", "bar", "foo")]),
        ("foo", [("b.py", "foo", "bar")]),
        ("a\r\nx", [("a.py", "x", "z\nw")]),
    ]:
        with pytest.raises(Unsupported):
            compile_leg({"a.py": text, "b.py": text}, edits, "a.py")


def test_identical_post_edit_view_and_feedback_only_history():
    class Tokenizer:
        def apply_chat_template(self, messages, **kwargs):
            return json.dumps(messages, ensure_ascii=False)

    prompts = contexts(Tokenizer(), "issue", {"a.py": "before"}, {"b.py": "after"},
                       "same action", "status", "public check")
    views = {k: json.loads(v) for k, v in prompts.items()}
    assert views["control"] == views["H0"][:2] == views["H1"][:2]
    assert "before" in prompts["first"] and "after" not in prompts["first"]
    assert "after" in prompts["control"] and "before" not in prompts["control"]
    assert views["H0"][:-1] == views["H1"][:-1]
    assert views["H1"][-1]["content"] == views["H0"][-1]["content"]+"\npublic check"
