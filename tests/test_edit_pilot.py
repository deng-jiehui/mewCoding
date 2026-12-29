import asyncio
from types import SimpleNamespace

import pytest

from scripts.eval_edit_pilot import CHECK, candidate, problems, render


class Tokenizer:
    def apply_chat_template(self, messages, **kwargs):
        return messages[1]["content"]


def test_window_around_public_line_is_shared():
    case = SimpleNamespace(path="src/a.py", line=220)
    source = "".join(f"line {n}\n" for n in range(1, 501))
    plain = render(Tokenizer(), case, "problem", source, "H0")
    check = render(Tokenizer(), case, "problem", source, "H1")
    assert check == plain.replace("problem", "problem\n" + CHECK)
    assert "line 220\n" in plain
    assert "line 39\n" not in plain and "line 281\n" not in plain


def test_only_pinned_dev_split_can_load(tmp_path):
    (tmp_path / "dev.parquet").write_bytes(b"unknown")
    with pytest.raises(ValueError, match="Unexpected dev"):
        list(problems(tmp_path))


def test_candidate_is_a_diff_without_writing_to_repository(tmp_path):
    target = tmp_path / "a.py"
    target.write_text("x = 1\n")
    call = (
        "<tool_call>\n<function=edit_file>\n<parameter=path>\na.py\n</parameter>\n"
        "<parameter=old_string>\nx = 1\n</parameter>\n"
        "<parameter=new_string>\nx = 2\n</parameter>\n</function>\n</tool_call>"
    )
    def run(text):
        return asyncio.run(candidate("src/a.py", target.read_text(), text))

    status, diff = run(call)
    assert status == "candidate" and "--- a/src/a.py" in diff
    assert "-x = 1\n+x = 2" in diff
    assert run(call.replace("a.py", "../a.py")) == ("invalid_call", "")
    assert run(call.replace("x = 1", "x = 3")) == ("rejected_edit", "")
    assert target.read_text() == "x = 1\n"


def test_focus_keeps_whole_decorated_method_and_drops_distant_method():
    from scripts.eval_edit_pilot import focused_source

    source = (
        "class A:\n    @property\n    def near(self):\n        return 1\n"
        + "\n" * 20
        + "    def far(self):\n        return 2\n"
    )
    assert focused_source(source, 4) == source.split("\n\n")[0] + "\n"


def test_focus_falls_back_to_bounded_window_without_function():
    from scripts.eval_edit_pilot import focused_source

    source = "".join(f"x = {n}\n" for n in range(100))
    window = focused_source(source, 50)
    assert window.startswith("x = 19\n") and window.endswith("x = 79\n")


def test_refinement_refuses_wrong_split(tmp_path):
    from scripts.eval_refinement import examples

    path = tmp_path / "unknown"
    path.write_text("unrelated")
    with pytest.raises(ValueError, match="validation inputs"):
        examples(path)


def test_path_schema_only_changes_path_enum():
    class Capture:
        def apply_chat_template(self, messages, **kwargs):
            return messages, kwargs["tools"][0]["function"]["parameters"]

    case = SimpleNamespace(path="pkg/a.py", line=2)
    for original, bound in (("H0", "H3"), ("H2", "H2P")):
        def show(harness):
            return render(Capture(), case, "issue", "def f():\n    pass\n", harness)

        changed = show(bound)
        plain = show(original)
        assert changed[1]["properties"]["path"].pop("enum") == ["a.py"]
        assert changed == plain
        assert "enum" not in plain[1]["properties"]["path"]


def test_refinement_range_is_one_based_and_bounded(tmp_path, monkeypatch):
    import hashlib
    from scripts import eval_refinement

    path = tmp_path / "dev"
    path.write_bytes(b"a\nb\nc\n")
    monkeypatch.setattr(eval_refinement, "SOURCE_SHA", hashlib.sha256(path.read_bytes()).hexdigest())
    assert eval_refinement.examples(path, 2, 2) == ["b", "c"]
    for args in ((0, 1), (2, 0), (2, 3)):
        with pytest.raises(ValueError):
            eval_refinement.examples(path, *args)
