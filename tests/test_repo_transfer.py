import ast

import pytest

from scripts.own_eval import repo_check as env, repo_panel, repo_run as run, rewrite_audit

SOURCE = '''def echo(x: int):
    """Keep x.

    >>> echo(42)
    42
    """
    return x
'''
FILES = {"sample.py": SOURCE.encode(), "tests/test_sample.py": b"def test_known(): assert echo(3)==3"}
TASK = repo_panel.spec(0, "example/lib", "sample.py", ast.parse(SOURCE).body[0])


def test_first_literal_example_and_no_solution_in_description():
    assert TASK["example"] == "assert echo(42) == 42"
    assert TASK["description"] == "Keep x."
    assert "return" not in str(TASK)
    assert repo_panel.example(">>> echo(f())\n2\n>>> echo(0)\n0", "echo") == ("echo(0)", "0")
    assert repo_panel.example(">>> echo(3)\nopen('x')", "echo") is None
    assert repo_panel.example(">>> list(echo([3]))\n[3]", "echo") == ("list(echo([3]))", "[3]")


def test_reject_visible_overlap():
    assert not env.overlap(FILES, TASK)
    assert env.overlap(dict(FILES, test_other=b""), dict(TASK, description="42"))
    assert env.overlap({**FILES, "tests/other.py": b"x = [42, 7]"}, TASK)


def test_scope_and_preservation():
    new = env.replace(FILES, TASK, "def echo(x):\n    return x+1\n")
    assert new["sample.py"].decode().startswith(SOURCE.split("    return")[0])
    assert b"return x + 1" in new["sample.py"]
    assert new["tests/test_sample.py"] == FILES["tests/test_sample.py"]
    assert b"raise AssertionError" in env.replace(FILES, TASK, None)["sample.py"]
    assert FILES["sample.py"] == SOURCE.encode()


@pytest.mark.parametrize("code", ["def other(x): return x", "def echo(y): return y",
                                  "def echo(x): return open('x')", "def echo(x): return x\nprint(4)"])
def test_reject_out_of_scope(code):
    with pytest.raises(ValueError):
        env.replace(FILES, TASK, code)


def test_unchanged_suite_required(monkeypatch):
    monkeypatch.setattr(env, "visible", lambda *_: True)
    monkeypatch.setattr(env, "outcomes", lambda *_: {"other": True})
    action = dict(text="def echo(x): return 1", truncated=False)
    assert run.evaluate(FILES, TASK, action, {}, ["fixed"]) == {"status": "unverified"}


def test_hidden_regression_and_no_execution_of_truncated_text(monkeypatch):
    before = dict(status="verified", visible=False, failed=["a"])
    action = dict(inputs=20, outputs=320, seconds=1, text="", truncated=True)
    score = run.grade(FILES, TASK, action, {}, [], before)
    assert not score["solved"] and not score["regression"] and score["status"] == "truncated"
    monkeypatch.setattr(env, "visible", lambda *_: True)
    monkeypatch.setattr(env, "outcomes", lambda *_: {"a": True, "b": False})
    score = run.grade(FILES, TASK, dict(action, text="def echo(x): return 1", truncated=False),
                      {}, ["a", "b"], before)
    assert score["example_pass"] and not score["solved"] and score["regression"]
    assert score["lost"] == score["fixed"] == 1


def test_hidden_failure_never_causes_retry(monkeypatch, tmp_path):
    monkeypatch.setattr(run.cpu, "prompt", lambda *_: ("description", {}))
    monkeypatch.setattr(run.fmt, "sample", lambda *_: dict(inputs=1, outputs=1, seconds=1))
    monkeypatch.setattr(run, "evaluate", lambda *_: dict(status="verified", visible=True, failed=["h"]))
    monkeypatch.setattr(run.rewrite, "prompts", lambda *_: pytest.fail("hidden test used to retry"))
    result = run.collect(tmp_path, dict(index=0, prompt={}), TASK, FILES, [], {}, None, None)
    assert result["status"] == "visible_pass" and not run.summary([TASK], [result])["first_solved"]


def test_replay_unknowns_are_excluded_from_pairs():
    actions = {a: dict(outcomes=[True]*3) for a in run.rewrite.ARMS}
    actions["blind"] = dict(outcomes=None)
    report = rewrite_audit.detail([dict(id=7, status="compared", initial=dict(outcomes=[False]*3), records=actions)])
    assert report["pairs"]["blind"]["unknown"] == [7]
    assert not report["pairs"]["blind"]["gains"]
