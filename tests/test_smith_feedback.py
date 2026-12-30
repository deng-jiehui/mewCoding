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
    monkeypatch.setattr(scoring, "assess", lambda t, src: calls.append(src) or dict(passed=src == "win"))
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
