import json

import pytest

from scripts.own_eval import mbpp_audit as audit, retry_run as run

SIG = "def add(a, b):"
DRAFT = SIG + "\n    return a - b\n"
GOOD = SIG + "\n    return a + b\n"
TESTS = ["assert add(1, 2) == 3", "assert add(0, 0) == 0", "assert add(-1, 9) == 8"]


def action(text=GOOD):
    return dict(text=text, truncated=False, inputs=88, outputs=40, seconds=1)


def test_frozen_next_panel(tmp_path):
    ids = run.screen.ids()
    assert len(set(ids)) == 96 and not set(ids) & set(run.panel.task_ids())
    assert run.freeze(tmp_path / "ids.json", ids) == run.screen.IDS
    assert run.screen.input_key(TESTS[0]) == run.screen.input_key("assert add(1,2)==4")
    assert run.digest(SIG) in run.screen.previous_keys([dict(text="add", code=GOOD, test_list=TESTS)])


def test_evidence_must_be_present_but_inert():
    audit.verify_action(dict(truncated=True, partial="text", outputs=320, text=""))
    for changed in ({"partial": ""}, {"text": "execute"}, {"outputs": 319}):
        with pytest.raises(ValueError):
            audit.verify_action({**dict(truncated=True, partial="text", outputs=320, text=""), **changed})


def test_feedback_and_blind_do_not_expose_extra_information(monkeypatch):
    class Ids:
        def tolist(self):
            return [1]

    class Tok:
        input_ids = [Ids()]

        def __call__(self, text, **kwargs):
            return self if kwargs else {"input_ids": [1]}

    monkeypatch.setattr(run.cpu, "prompt", lambda tok, s, sig: (s + sig, {}))
    monkeypatch.setattr(run.fmt.panel, "render", lambda tok, s, view, **kw: s + view["solution.py"])
    arms = run.prompts(Tok(), "add", SIG, DRAFT, TESTS[0])
    assert tuple(arms) == run.ARMS and arms["blind"][0] == "add" + SIG
    for arm, (text, _) in arms.items():
        assert (TESTS[0] in text) == arm.endswith("_feedback")
        assert "return a + b" not in text
        assert ("return a - b" in text) == (arm != "blind")
    for kind in ("rewrite", "line"):
        assert arms[kind + "_feedback"][0].replace("\n未通过的断言：" + TESTS[0], "") == arms[kind + "_status"][0]


@pytest.mark.parametrize("labels", [[True, False, False], [True, True, True], None])
def test_held_errors_cannot_start_a_retry(tmp_path, monkeypatch, labels):
    monkeypatch.setattr(run.cpu, "prompt", lambda *a: ("add", {}))
    monkeypatch.setattr(run.fmt, "sample", lambda *a: action(DRAFT))
    monkeypatch.setattr(run.panel, "score", lambda *a: labels)
    monkeypatch.setattr(run, "prompts", lambda *a: pytest.fail("retry on hidden evidence"))
    result = run.task(tmp_path, dict(id=1, signature=SIG, prompt={}), "add", TESTS, {}, None, None)
    assert "records" not in result


def test_regression_and_unverified_not_repairs(monkeypatch):
    before = [False, True, False]
    for outcome, repaired, regressed in ((None, False, None), ([True, False, True], False, True),
                                         ([True]*3, True, False)):
        monkeypatch.setattr(run.panel, "score", lambda *a: outcome)
        r = run.grade(DRAFT, "blind", action(), SIG, TESTS, {}, before)
        assert r["regression"] == regressed and r["repaired"] == repaired
        assert r["hidden_gain"] == repaired


def test_partial_and_structural_repeat_keep_original(monkeypatch):
    monkeypatch.setattr(run.panel, "score", lambda *a: pytest.fail("unnecessary execution"))
    before = [False, True, False]
    for arm in run.ARMS:
        r = run.grade(DRAFT, arm, dict(action(""), truncated=True, partial=GOOD), SIG, TESTS, {}, before)
        assert r["status"] == "truncated" and r["outcomes"] == before
    repeated = run.grade(DRAFT, "rewrite_feedback", action(DRAFT + "# comment"), SIG, TESTS, {}, before)
    assert repeated["status"] == "same_ast" and repeated["outcomes"] == before


def test_resume_does_not_resample_or_change_seed(tmp_path):
    path = tmp_path / "blind.json"
    meta = dict(sha=run.digest("x"), tokens=88)
    cached = dict(action(), seed=43, prompt=meta)
    path.write_text(json.dumps(cached))
    assert run.retry(path, None, None, "x", meta) == cached
    path.write_text(json.dumps(dict(cached, seed=42)))
    with pytest.raises(ValueError, match="checkpoint"):
        run.retry(path, None, None, "x", meta)
