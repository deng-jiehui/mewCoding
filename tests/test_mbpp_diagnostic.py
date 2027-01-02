import pytest

from scripts.own_eval import mbpp_panel as panel, mbpp_run as run
from scripts.smith_budget import call

SIG = "def add(a, b):"
BAD = SIG + "\n    return a - b\n"
CHECKS = ["assert add(1, 2) == 3", "assert add(0, 0) == 0", "assert add(-2, 4) == 2"]


def test_train_only(tmp_path):
    ids = panel.task_ids()
    assert len(set(ids)) == 64 and all(601 <= i <= 974 for i in ids)
    assert panel.freeze(tmp_path / "ids.json", ids) == panel.IDS


@pytest.mark.parametrize("source", [
    "import os\n" + BAD, "@print\n" + BAD, BAD + "print(1)\n",
    SIG + "\n    return a.__class__\n", SIG + "\n    return open('file')\n",
    SIG + "\n    return a.format(b)\n", "def add(a, b=input()): return a+b",
    SIG + "\n    global x\n    x = 5", SIG + "\n    return (lambda: 1)()",
    "# coding: utf-7\n" + BAD,
])
def test_unsafe_or_unsupported_programs_never_run(source, monkeypatch):
    monkeypatch.setattr(panel, "run", lambda *_: pytest.fail("unexpected execution"))
    with pytest.raises(ValueError):
        panel.score(source, SIG, CHECKS, {})


def test_assertion_gate_and_dedup():
    row = dict(task_id=700, text="sum", code=BAD, test_list=CHECKS, test_setup_code="", challenge_test_list=[])
    seen = set()
    assert panel.screen(row, seen) == SIG
    with pytest.raises(ValueError, match="duplicate"):
        panel.screen(row, seen)
    for bad in [CHECKS[0], "assert other(1, 1) == 2", "assert add(open('x'), 2) == 1",
                "assert add(1, 2) == 3; print(42)"]:
        with pytest.raises(ValueError):
            panel.checks("add", CHECKS[:2] + [bad])


def test_worker_scores_exact_nodes_or_unknown(monkeypatch):
    def fake(files, libs, target, timeout):
        assert files["solution.py"] == BAD.encode()
        assert all(test in files[target].decode() for test in CHECKS)
        return dict(outcomes=outcomes, exit=1, invalid=[])

    monkeypatch.setattr(panel, "run", fake)
    outcomes = {"test_cases.py::test_0": "failed", "test_cases.py::test_1": "passed"}
    assert panel.score(BAD, SIG, CHECKS, {}) is None
    outcomes["test_cases.py::test_2"] = "skipped"
    assert panel.score(BAD, SIG, CHECKS, {}) is None
    outcomes["test_cases.py::test_2"] = "failed"
    assert panel.score(BAD, SIG, CHECKS, {}) == [False, True, False]


def test_only_failed_first_draft_enters_edit_and_resume(tmp_path, monkeypatch):
    item = dict(id=1, signature=SIG, prompt={})
    monkeypatch.setattr(run.cpu, "prompt", lambda *a: ("sum", {}))
    calls, scores = [], []

    def sample(path, model, tok, text, prompt):
        calls.append(path.stem)
        return dict(text=BAD if path.stem == "first" else call("solution.py", "    return a - b\n",
                    "    return a + b\n"), truncated=False, inputs=40, outputs=32, seconds=1)

    def render(tok, issue, files):
        assert files == {"solution.py": BAD.encode()} and issue == "sum\n" + SIG
        return {"solution.py": BAD}, dict.fromkeys(run.fmt.ARMS, issue), dict.fromkeys(run.fmt.ARMS, dict(tokens=40))

    def score(code, *args):
        scores.append(code)
        if code == BAD:
            return [False, True, False]
        assert calls == ["first", *run.fmt.ARMS]
        return [True, False, True] if len(scores) == 2 else None

    monkeypatch.setattr(run.fmt, "sample", sample)
    monkeypatch.setattr(run.fmt, "render", render)
    monkeypatch.setattr(panel, "score", score)
    args = (tmp_path, item, "sum", CHECKS, {}, None, None)
    result = run.task(*args)
    assert result["records"]["text"]["regression"] is True
    assert result["records"]["text_min"]["regression"] is None
    assert run.task(*args) == result and len(scores) == 3
    report = run.summary([dict(status="verified")], [result])
    assert report["calls"] == 5 and report["arms"]["text_min"]["unverified"] == 1
    assert report["arms"]["range"]["invalid_call"] == 1
    assert report["optimizer_steps"] == 0


@pytest.mark.parametrize("outcomes,status", [(None, "unverified"), ([True] * 3, "solved")])
def test_no_retry_for_unknown_or_success(tmp_path, monkeypatch, outcomes, status):
    monkeypatch.setattr(run.cpu, "prompt", lambda *a: ("sum", {}))
    monkeypatch.setattr(run.fmt, "sample", lambda *a: dict(text=BAD, truncated=False,
                                                          inputs=50, outputs=30, seconds=2))
    monkeypatch.setattr(panel, "score", lambda *a: outcomes)
    monkeypatch.setattr(run.fmt, "render", lambda *a: pytest.fail("unexpected edit"))
    assert run.task(tmp_path, dict(id=1, signature=SIG, prompt={}), "sum",
                    CHECKS, {}, None, None)["status"] == status
