import json

import pytest

from mewcode.training.edits import parse_edit
from scripts import smith_budget as budget


class Tokenizer:
    eos_token_id = 0

    def encode(self, text, *, add_special_tokens):
        assert not add_special_tokens
        return list(map(ord, text))

    def __call__(self, text):
        return {"input_ids": self.encode(text, add_special_tokens=False)}


def rendered():
    return dict(first="task", control="updated", H0="previous", H1="previous\nobservation")


def test_exact_boundary_matches_training_and_generation():
    views = dict(rendered(), H1="v"*1728)
    result = budget.audit_tokens(Tokenizer(), views, "a"*319, "b"*319)
    assert result["masks_checked"] and result["overflow"] == []
    assert result["target_with_eos"] == result["previous_with_eos"] == 320
    views["H1"] += "x"
    result = budget.audit_tokens(Tokenizer(), views, "a"*320, "b"*320)
    assert result["overflow"] == ["H1", "previous", "target"]
    assert not result["masks_checked"]
    with pytest.raises(ValueError, match="Invalid target"):
        budget.audit_tokens(Tokenizer(), views, "a", "b\x00")


@pytest.mark.parametrize("where", [0, -2, -1])
def test_loss_on_history_or_wrong_target_or_stop_is_rejected(monkeypatch, where):
    encode = budget.encode_completion

    def corrupt(tok, context, text, maximum):
        ids, labels = encode(tok, context, text, maximum)
        if "observation" in context:
            labels[where] += 1
        return ids, labels

    monkeypatch.setattr(budget, "encode_completion", corrupt)
    with pytest.raises(ValueError, match="mask mismatch"):
        budget.audit_tokens(Tokenizer(), rendered(), "first", "fix")


def test_visible_source_and_feedback_only():
    files = {"a.py": "pass\n"*60, "tests/expected.py": "needle", "example.py": "needle"}
    assert budget.excerpt("needle", files) == {"a.py": "pass\n"*24}
    assert budget.feedback_tail(Tokenizer(), "abc\n"+"d"*192) == "d"*192
    assert budget.feedback_tail(Tokenizer(), "x"*193) == ""
    assert parse_edit(budget.call("a.py", "  a\n", "  b\n"))["new_string"] == "  b\n"
    with pytest.raises(ValueError, match="Ambiguous"):
        budget.replay(files, ("a.py", "pass", "return"))


def exchange(tool, args, response):
    fn = dict(name=tool, arguments=json.dumps(args))
    return [dict(role="assistant", tool_calls=[dict(id="1", function=fn)]),
            dict(role="tool", tool_call_ids=["1"], content=[dict(type="text", text="OBSERVATION:\n"+response)])]


def test_pair_requires_single_final_change_and_same_command():
    change = exchange("str_replace_editor", dict(path="/testbed/a.py", command="str_replace",
                                                old_str="x", new_str="y"),
                      "The file /testbed/a.py has been edited.")
    failure = exchange("bash", dict(command="pytest -q"), "1 failed")
    success = exchange("bash", dict(command="pytest -q"), "2 passed")
    wrong = exchange("bash", dict(command="pytest other"), "2 passed")
    files = {"a.py": "x"}
    edits, observation = budget.pair(change+failure+change+success, files)
    assert len(edits) == 2 and observation == "1 failed"
    for suffix in (wrong, success+change, success+failure, change+success):
        with pytest.raises(ValueError):
            budget.pair(change+failure+change+suffix, files)
