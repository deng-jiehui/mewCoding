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
    monkeypatch.setattr(scoring, "load", lambda _: [t])
    monkeypatch.setattr(scoring, "apply", lambda t, src, a, tool: ("applied", a["text"]))
    monkeypatch.setattr(scoring, "observe", lambda t, src, status, arm: arm)
    monkeypatch.setattr(scoring, "assess", lambda t, src, **kwargs: calls.append(src) or dict(passed=src == "win"))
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
    monkeypatch.setattr(scoring, "load", lambda _: [t])
    monkeypatch.setattr(scoring, "apply", lambda t, src, a, tool: ("applied", a["text"]))
    monkeypatch.setattr(scoring, "observe", lambda t, src, status, arm: "ok")
    monkeypatch.setattr(scoring, "assess", lambda t, src, **kw: dict(passed=src == "win"))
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
