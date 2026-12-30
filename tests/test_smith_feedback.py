import ctypes.util
import sys

import pytest

from scripts import score_smith_feedback as scoring
from scripts import smith_feedback as pilot
from scripts.smith_worker import evaluate


def test_statement_interpreter_rejects_unknown_code_and_non_iterators():
    header = "def split_at(n, seq):\n    "
    for body in ["import os\n    return seq, seq", "return seq, ()", "return fn(seq)",
                 "return seq.other(), seq", "return tee(seq, 10)"]:
        with pytest.raises((ValueError, KeyError)):
            evaluate("split_at", header+body, [1, [1, 2]])
    assert evaluate("split_at", header+"return tee(seq)", [1, [4]]) == [[4], [4]]
    assert evaluate("iscommentline", "def iscommentline(line):\n    return line.startswith('!')", "!ok")


def fixture():
    text = "def iscommentline(line):\n    return False\n"
    path = "pkg/demo.py"
    bind = pilot.Body.bind(path, text, text.splitlines()[0], require_docstring=False)
    return pilot.Task("iscommentline", "issue", text, bind)


def test_compact_only_changes_bound_function_and_default_requires_docstring():
    t = fixture()
    with pytest.raises(ValueError):
        pilot.Body.bind(t.binding.path, t.original, t.original.splitlines()[0])
    action = dict(truncated=False, text="<tool_call>\n<function=replace_body>\n<parameter=body>\n"
                  "return True\n</parameter>\n</function>\n</tool_call>")
    assert pilot.apply(t, t.original, action, "body") == ("applied", t.original.replace("False", "True"))
    assert pilot.apply(t, t.original, action, "edit") == ("invalid_call", t.original)
    assert pilot.apply(t, t.original, dict(action, truncated=True), "body") == ("invalid_call", t.original)


@pytest.mark.skipif(sys.platform != "linux" or not ctypes.util.find_library("seccomp"),
                    reason="Restricted Linux worker only")
def test_public_feedback_comes_from_restricted_process():
    task = fixture()
    assert pilot.check(task, task.original, ["#a", "value"]) == [("#a", True, False)]
    assert pilot.check(task, task.original.replace("False", "fn()"), ["#a"]) is None
    assert "#qwe" not in pilot.observe(task, task.original, "applied", "status")
    assert "#qwe" in pilot.observe(task, task.original, "applied", "feedback")


def test_replay_requires_all_arms_and_deduplicates_feedback_wins(tmp_path, monkeypatch):
    t = fixture()
    calls = []
    monkeypatch.setattr(scoring, "load", lambda _, **kwargs: [t])
    monkeypatch.setattr(scoring, "apply", lambda t, src, a, tool: ("applied", a["text"]))
    monkeypatch.setattr(scoring, "observe", lambda t, src, status, arm: arm)
    monkeypatch.setattr(scoring, "assess", lambda t, src, **kwargs: calls.append(src) or dict(passed=src == "win", verdict="passed" if src == "win" else "failed"))
    for m in pilot.MODELS:
        for tool in pilot.TOOLS:
            for arm in ("first", *pilot.ARMS):
                with pytest.raises(FileNotFoundError):
                    scoring.score(None, tmp_path)
                assert not calls
                key = f"{m}-{tool}-{arm}"
                action = dict(text="win" if arm == "feedback" else "loss", inputs=20, outputs=10, truncated=False)
                pilot.write(tmp_path/f"{key}.json", dict(key=key, actions={t.name: action}, seconds=1,
                                                          observations={t.name: arm}))
    report = scoring.score(None, tmp_path)
    assert report["feedback_only_tasks"] == [t.name]
    assert len(report["reports"]) == 4
    assert report["reports"]["R8-body"][t.name]["feedback"]["outputs"] == 20


def test_guarded_scoring_only_accepts_boolean_empty_string_guards():
    source = "def iscommentline(line):\n    if not line:\n        return False\n    return True"
    with pytest.raises(ValueError):
        evaluate("iscommentline", source, "text")
    assert not evaluate("iscommentline", source, "", guards=True)
    assert evaluate("iscommentline", source, "text", guards=True)
    for invalid in ("fn()", "line", "0", "open('unknown')"):
        with pytest.raises(ValueError):
            evaluate("iscommentline", source.replace("False", invalid), "", guards=True)
    with pytest.raises(ValueError):
        evaluate("iscommentline", source.replace("not line", "not line.strip()"), "", guards=True)


def test_changes_observation_uses_only_public_behavior(monkeypatch):
    task = fixture()
    seen = []

    def errors(t, source, samples):
        assert samples == pilot.PUBLIC[t.name]
        seen.append(source)
        return [(samples[0 if source == task.original else 1], True, False)]

    monkeypatch.setattr(pilot, "check", errors)
    msg = pilot.observe(task, "revised", "applied", "changes")
    assert "原先失败，现在通过" in msg and "原先通过，现在失败" in msg
    assert seen == ["revised", task.original]
    assert all(repr(v) in msg for v in pilot.PUBLIC[task.name])
    for outcome in ([], None):
        monkeypatch.setattr(pilot, "check", lambda *_: outcome)
        assert (pilot.observe(task, "unchanged", "applied", "changes")
                == pilot.observe(task, "unchanged", "applied", "feedback"))


def test_paired_changes_exclude_control_wins_and_count_losses(tmp_path, monkeypatch):
    t = fixture()
    monkeypatch.setattr(scoring, "load", lambda _, **kwargs: [t])
    monkeypatch.setattr(scoring, "apply", lambda t, src, a, tool: ("applied", a["text"]))
    monkeypatch.setattr(scoring, "observe", lambda t, src, status, arm: "ok")
    monkeypatch.setattr(scoring, "assess", lambda t, src, **kw: dict(passed=src == "win", verdict="passed" if src == "win" else "failed"))
    for model in pilot.MODELS:
        for tool in pilot.TOOLS:
            for arm in ("first", *pilot.ARMS, "changes"):
                key = f"{model}-{tool}-{arm}"
                win = (arm == "changes") if model == "M0" else arm == "feedback"
                action = dict(text="win" if win else "loss", inputs=10, outputs=5, truncated=False)
                pilot.write(tmp_path/f"{key}.json", dict(key=key, actions={t.name: action}, seconds=1,
                                                          observations={t.name: "ok"}))
    result = scoring.score(None, tmp_path, changes=tmp_path)
    assert result["changes_only_tasks"] == result["changes_losses"] == [t.name]
    assert result["reports"]["R8-edit"][t.name]["feedback_only"]
    assert not result["reports"]["M0-body"][t.name]["feedback_only"]


@pytest.mark.parametrize("counts, verdict", [
    ((4, 3, 6), "passed"), ((3, 3, 6), "failed"),
    ((4, None, 6), "unverified"), ((0, 0, None), "unverified"),
])
def test_assessment_distinguishes_missing_checks(monkeypatch, counts, verdict):
    t = fixture()
    results = iter(counts)

    def checker(task, source, samples, **kwargs):
        n = next(results)
        return None if n is None else samples[n:]

    monkeypatch.setattr(scoring, "check", checker)
    assessment = scoring.assess(t, "modified")
    assert assessment["verdict"] == verdict
    assert assessment["passed"] == (verdict == "passed")


@pytest.mark.parametrize("missing", ["first", "status", "feedback"])
def test_only_verified_control_failures_count_as_corrections(missing):
    def result(verdict):
        return dict(verdict=verdict, passed=verdict == "passed")

    row = dict(first=result("failed"))
    for arm in ("status", "feedback", "changes"):
        row[arm] = dict(final=result("passed" if arm == "changes" else "failed"),
                        status=["applied", "applied"])
    assert scoring.correction(row, "changes", pilot.ARMS) == "semantic"
    target = row["first"] if missing == "first" else row[missing]["final"]
    target.update(result("unverified"))
    assert scoring.correction(row, "changes", pilot.ARMS) == "unverified_to_pass"
    target.update(result("passed"))
    assert scoring.correction(row, "changes", pilot.ARMS) == "none"
    target.update(result("failed"))
    row["status"]["status"][1] = "invalid_call"
    assert scoring.correction(row, "changes", pilot.ARMS) == "none"


@pytest.mark.skipif(sys.platform != "linux" or not ctypes.util.find_library("seccomp"),
                    reason="Restricted Linux worker only")
def test_known_behavior_controls_and_unsupported_code(monkeypatch):
    t = fixture()
    bad = t.original
    assert scoring.assess(t, bad)["verdict"] == "failed"
    assert scoring.assess(t, bad.replace("False", "fn()"))["verdict"] == "unverified"
    assert pilot.check(t, bad.replace("False", "line.startswith('#')"), ["#one", "text"]) == []
    monkeypatch.setattr(scoring, "GROUPS", {"toy": {t.name: ["#one", "text"]}})
    assert scoring.assess(t, bad.replace("False", "line.startswith('#')"))["passed"]


def test_comparison_interpreter_rejects_other_fields_calls_and_chains():
    header = "def __call__(self, retry_state):\n    return "
    compare = "self.max_attempt_number == retry_state.attempt_number"
    assert evaluate("__call__", header+compare, [2, 2])
    assert not evaluate("__call__", header+compare, [2, 1])
    for expr in ("self.other == retry_state.attempt_number", "fn() == 3", compare+" == 1",
                 compare+"\n    return True", compare.replace("self.", "self.inner.")):
        with pytest.raises((ValueError, KeyError)):
            evaluate("__call__", header+expr, [2, 2])


def test_numeric_unpack_fallback_and_unsupported_syntax():
    source = """def parse_rect(o):
    try:
        a,b,c,d = o
        return float(d), float(c), float(b), float(a)
    except ValueError:
        return 1.0, 2.0, 3.0, 4.0
"""
    assert evaluate("parse_rect", source, ["2", 4, 5, 6]) == [6., 5., 4., 2.]
    for sample in ([], ["bad", 4, 5, 6]):
        assert evaluate("parse_rect", source, sample) == [1., 2., 3., 4.]
    for invalid in (source.replace("float(d)", "fn(d)"), source.replace("ValueError", "Exception"),
                    source.replace("1.0", "fn()"), source.replace("a,b,c,d", "float,b,c,d"),
                    source+"    finally:\n        fn()"):
        with pytest.raises(ValueError):
            evaluate("parse_rect", invalid, [1, 2, 3, 4])
