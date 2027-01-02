import pytest

from scripts.own_eval import retry_audit as audit, rewrite_run as run


def test_disjoint_replication_ids(tmp_path):
    ids = run.screen.ids()
    assert len(set(ids)) == 96 and not set(ids) & set(run.prev.panel.task_ids() + run.prev.screen.ids())
    assert run.freeze(tmp_path / "ids.json", ids) == run.screen.IDS


def test_call_boundary_not_string_splitting():
    assert run.failed_call("assert f('x==y') == 'secret'") == "f('x==y')"
    with pytest.raises(ValueError):
        run.failed_call("assert f(1) != 2")
    with pytest.raises(ValueError):
        run.failed_call("assert f(1) == 2; g()")


def test_fixed_prompt_controls(monkeypatch):
    dummy = {a: (a, {}) for a in run.prev.ARMS}
    monkeypatch.setattr(run.prev, "prompts", lambda *args: dummy)
    monkeypatch.setattr(run.cpu, "prompt", lambda tok, request, sig: (request, {}))
    variants = run.prompts(None, "task", "def f(x):", "def f(x):\n    return 0\n",
                           "assert f('input') == 'secret'")
    assert tuple(variants) == run.ARMS
    for arm in run.ARMS[:-1]:
        assert variants[arm] == dummy[arm]
    text = variants["rewrite_input"][0]
    assert "f('input')" in text and "secret" not in text and "return 0" in text


def record(index, control, feedback):
    return dict(id=index, initial=dict(outcomes=[False, True, False]),
                records={"blind": dict(outcomes=control), "rewrite_feedback": dict(outcomes=feedback)})


def test_separate_visible_hidden_regression_and_unknown():
    failed = [False, True, False]
    fixed = [True, True, True]
    matched = [record(1, failed, fixed), record(2, fixed, [True, False, True]),
               record(3, failed, [False, True, True]), record(4, failed, None)]
    data = audit.breakdown(matched, "rewrite_feedback")
    assert data["repaired"] == [1] and data["visible"] == [1, 2]
    assert data["only_visible_passed"] == data["regression"] == [2]
    assert data["hidden_pass"] == [1, 3] and data["hidden_fixed"] == 3
    assert data["unverified"] == [4]
    assert run.contrast(matched, "blind") == dict(n=3, unknown=1, gain=1, loss=1, exact_p=1)
    assert audit.paired_p(2, 0) == 0.5 and audit.paired_p(3, 1) == 0.625
    matched[0]["initial"]["outcomes"][0] = True
    with pytest.raises(ValueError):
        audit.breakdown(matched, "blind")


def test_hidden_failure_cannot_trigger_retry(tmp_path, monkeypatch):
    monkeypatch.setattr(run.cpu, "prompt", lambda *_: ("prompt", {}))
    monkeypatch.setattr(run.fmt, "sample", lambda *_: dict(inputs=10, outputs=4, seconds=1))
    monkeypatch.setattr(run.prev, "initial", lambda *_: dict(status="visible_pass", outcomes=[True, False, False]))
    monkeypatch.setattr(run, "prompts", lambda *_: pytest.fail("retried using hidden outcomes"))
    result = run.task(tmp_path, dict(id=1, signature="sig", prompt={}), "task", ["a", "b", "c"], {}, None, None)
    assert result["status"] == "visible_pass" and "records" not in result
