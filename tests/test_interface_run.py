import pytest

from scripts.own_eval import interface_run as experiment

FAIL = "tests/test_demo.py::test_0"
KEEP = "tests/test_demo.py::test_3"
ROW = dict(FAIL_TO_PASS=[FAIL], PASS_TO_PASS=[KEEP])


def report(working=True, **extra):
    outcomes = {FAIL: "passed" if working else "failed", KEEP: "passed", **extra}
    return dict(outcomes=outcomes, invalid=[], exit=int("failed" in outcomes.values()))


def test_node_list_is_label_free_and_cannot_inject_flags():
    reverse = dict(FAIL_TO_PASS=[KEEP], PASS_TO_PASS=[FAIL])
    assert experiment.inventory(ROW) == experiment.inventory(reverse)
    for bad in ["--collect-only", FAIL + "\n-p plugin", KEEP]:
        with pytest.raises(ValueError):
            experiment.inventory(dict(ROW, FAIL_TO_PASS=[bad]))


def test_both_suites_required_for_success():
    baseline = experiment.compare(ROW, report(False), report(False, other="passed"))
    assert baseline["baseline"] and baseline["consistent"] and not baseline["full_exact"]
    fixed = experiment.compare(ROW, report(), report(other="passed"), baseline)
    assert fixed["verified_success"]
    for altered in [report(), report(other="failed"), report(unexpected="passed"),
                    report(False, other="passed"), report(other="skipped"),
                    dict(report(other="passed"), invalid=[KEEP])]:
        assert not experiment.compare(ROW, report(), altered, baseline)["verified_success"]
    assert not experiment.compare(ROW, report(other="passed"), report(other="passed"))["consistent"]


def test_collect_same_budget_and_resume_without_regrading(tmp_path, monkeypatch):
    files = {"src/isodate/demo.py": b"def fn():\n    return 0\n"}
    labels = experiment.ARMS
    prompts = dict.fromkeys(labels, "shared")
    item = dict(index=8, prompts=prompts, base=experiment.compare(ROW, report(False), report(False)))
    monkeypatch.setattr(experiment, "fixtures", lambda *_: (files, {"tests/test_demo.py": b"secret"}))
    monkeypatch.setattr(experiment, "render", lambda *args: ({}, dict(zip(labels, labels)), prompts))
    samples = []
    grades = []

    def sample(folder, arm, model, tok, text, seed):
        assert arm == text and seed == 42
        samples.append(arm)
        return dict(text=arm, inputs=100, outputs=30, seconds=1)

    def apply(source, view, action):
        assert source == files and len(samples) >= 4
        if action["text"] == "both":
            return "applied", source
        return "invalid_call", source

    def grade_state(row, state, deps, base):
        grades.append(row)
        assert state["tests/test_demo.py"] == b"secret"
        return experiment.compare(row, report(), report(), base)

    monkeypatch.setattr(experiment.pilot, "sample", sample)
    monkeypatch.setattr(experiment.pilot, "apply", apply)
    monkeypatch.setattr(experiment, "grade_state", grade_state)
    for _ in range(2):
        result = experiment.collect(None, ROW, item, None, None, None, tmp_path / "interface" / "8")
        summary = experiment.summarize([item] * 16, [result])
        assert summary["gain"] == 1 and summary["loss"] == 0
        assert summary["frozen"] == 16 and summary["evaluated"] == 1
        assert summary["optimizer_steps"] == 0
    assert grades == [ROW]
