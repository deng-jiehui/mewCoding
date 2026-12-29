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
