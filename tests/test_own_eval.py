
import pytest

from scripts.own_eval import pilot
from scripts.own_eval.sandbox import populate
from scripts.own_eval.verify import evaluate
from scripts.smith_budget import call

SRC = "def sub(a,b):\n    return a + b\n"
PUBLIC = {"m.py": SRC.encode(), "test_m.py": b"from m import sub\ndef test_zero(): assert sub(1,0)==1\n"}
HIDDEN = {"test_extra.py": b"from m import sub\ndef test_two(): assert sub(1,2)==-1\n"}


def action(old, new, path="m.py"):
    return dict(text=call(path, old, new), truncated=False, inputs=100, outputs=40, seconds=1)


def test_restrict_to_visible_function_and_authorized_path():
    view = {"m.py": SRC}
    assert pilot.apply(PUBLIC, view, action("a + b", "a - b"))[0] == "applied"
    for edit in [action("a + b", "a - b", "test_m.py"), action("a", "z"),
                 action("a + b", "open('x')"), action("a + b", "a\nimport os"),
                 dict(action("a + b", "a - b"), truncated=True)]:
        assert pilot.apply(PUBLIC, view, edit)[1] == PUBLIC
    assert pilot.apply(PUBLIC, {"m.py": "def sub(a,b):\n"}, action("a + b", "a - b"))[1] == PUBLIC
    assert not pilot.local_change(SRC, "def changed(a,b):\n    return a + b\n")


def test_no_traversal(tmp_path):
    for path in ("../other", "/abs", "a//b", "x/../y", "./bad"):
        with pytest.raises(ValueError):
            populate(tmp_path, {path: b""})


def test_absent_or_unexpected_test_fails_closed():
    row = {"FAIL_TO_PASS": ["f"], "PASS_TO_PASS": ["p"]}
    g = evaluate(row, dict(outcomes={"p": "passed"}, exit=0, invalid=[]))
    assert not g["exact"] and not g["success"]
    g = evaluate(row, dict(outcomes={"p": "passed", "f": "passed", "x": "passed"}, exit=0, invalid=[]))
    assert not g["exact"]


def test_same_state_and_no_scoring_data_in_public_retry(tmp_path, monkeypatch):
    key = "test_m.py::test_zero"
    hidden = "test_extra.py::test_two"
    row = dict(problem_statement="subtract", FAIL_TO_PASS=[hidden], PASS_TO_PASS=[key])
    events = []
    monkeypatch.setattr(pilot, "fixture", lambda runs, i, public=False: PUBLIC if public else {**PUBLIC, **HIDDEN})
    monkeypatch.setattr(pilot, "prompt", lambda *args: "first prompt")
    monkeypatch.setattr(pilot, "view_of", lambda issue, state: {"m.py": state["m.py"].decode()})

    def contexts(tok, issue, initial, post, previous, status, observation):
        assert "a * b" in post["m.py"]
        assert observation == "E   AssertionError"
        return {"H0": "status", "H1": "feedback"}

    def sample(folder, name, model, tok, text, seed):
        events.append((name, text, seed))
        if name in ("first", "blind"):
            return action("a + b", "a * b")
        return action("a * b", "a - b" if name == "H1" else "a + b")

    def run(files, deps, target, mode="full"):
        if mode == "public":
            assert "test_extra.py" not in files
            return dict(invalid=[], outcomes={key: "failed"}, exit=1, errors=["E   AssertionError"])
        assert len(events) == 4
        ok = b"a - b" in files["m.py"]
        return dict(invalid=[], outcomes={key: "failed" if b"*" in files["m.py"] else "passed",
                                         hidden: "passed" if ok else "failed"}, exit=int(not ok))

    monkeypatch.setattr(pilot, "sample", sample)
    monkeypatch.setattr(pilot, "run", run)
    monkeypatch.setattr(pilot, "contexts", contexts)
    monkeypatch.setattr(pilot, "feedback_tail", lambda tok, s: s)
    monkeypatch.setattr(pilot, "evaluate", lambda row, report: dict(
        exact=True, success=not report["exit"], confirmed_failure=bool(report["exit"]),
        p2p=int(report["outcomes"][key] == "passed"), n_keep=1))
    result = pilot.task(None, 0, row, dict(public=1, exact=True, success=False), tmp_path, None, None, None)
    assert events == [("first", "first prompt", 42), ("H0", "status", 43),
                      ("H1", "feedback", 43), ("blind", "first prompt", 43)]
    assert result["wins"] == dict(H0=False, H1=True, blind=False)
    assert result["correction"] == "regression"


def test_offline_loading_disables_optional_hub_kernels(monkeypatch, tmp_path):
    import sys
    from types import SimpleNamespace
    from unittest.mock import Mock

    loader = Mock()
    bf16 = object()
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(bfloat16=bf16))
    monkeypatch.setitem(sys.modules, "transformers", SimpleNamespace(Qwen3_5ForCausalLM=loader))
    assert pilot.load_model(tmp_path) is loader.from_pretrained.return_value.eval.return_value
    loader.from_pretrained.assert_called_once_with(
        tmp_path, local_files_only=True, use_kernels=False, dtype=bf16, device_map={"": 0},
    )
