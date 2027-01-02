import json

import pytest

from scripts.own_eval import reserve_run as runner

panel = runner.panel


def test_distinct_held_back_train_ids_and_unique_inference_jobs(tmp_path):
    previous = panel.panel.task_ids() + panel.run.prev.screen.ids() + panel.run.screen.ids()
    assert len(panel.ids()) == 118 and sorted(previous + panel.ids()) == list(range(601, 975))
    jobs = list(runner.jobs(tmp_path))
    assert len({j["name"] for j in jobs}) == len(jobs) == 32
    assert {j["kind"] for j in jobs} == {"inference"}
    assert [(j["argv"][-3], int(j["argv"][-2])) for j in jobs] == [
        (m, s) for s in panel.SEEDS for m in panel.MODELS]


def test_checkpoint_cannot_change_seed(tmp_path):
    text = "prompt"
    meta = dict(sha=panel.run.digest(text), tokens=1)
    for action, seed in [(runner.fmt.sample, 142), (panel.run.prev.retry, 143)]:
        path = tmp_path / f"{seed}.json"
        data = dict(seed=seed, prompt=meta, inputs=1, outputs=12, truncated=False, text="draft")
        path.write_text(json.dumps(data))
        assert action(path, None, None, text, meta, seed) == data
        with pytest.raises(ValueError):
            action(path, None, None, text, meta, seed+1)


def test_recheck_before_model_load(tmp_path, monkeypatch):
    monkeypatch.setenv("MEW_JOB_DIR", str(tmp_path))
    monkeypatch.setattr(runner, "prepare", lambda *a: ([], None, None))
    monkeypatch.setattr(runner, "ready_for_load", lambda kind: False)
    monkeypatch.setattr(runner.fmt.pilot, "load_model", lambda *a: pytest.fail("early GPU load"))
    with pytest.raises(SystemExit) as err:
        runner.run(tmp_path, {}, "base", 42, runner.fmt.pilot.digest(runner.__file__))
    assert err.value.code == 75
    with pytest.raises(ValueError):
        runner.run(tmp_path, {}, "r8", 42, runner.fmt.pilot.digest(runner.__file__))


def test_same_draft_per_arm_no_hidden_inputs(tmp_path, monkeypatch):
    run = panel.run
    monkeypatch.setattr(run.cpu, "prompt", lambda *a: ("question", {"tokens": 1}))
    monkeypatch.setattr(run.fmt, "sample", lambda *a: dict(text="def foo(x): return 0", inputs=1,
                                                           outputs=2, seconds=1, truncated=False, seed=a[-1]))
    monkeypatch.setattr(run.prev, "initial", lambda *a: dict(status="visible_fail", outcomes=[False]*3))
    calls = []

    def prompts(*args):
        assert args[-1] == "public"
        return {arm: ("question", {"tokens": 1}) for arm in run.ARMS}

    def retry(*args):
        calls.append(args[-1])
        return dict(seed=args[-1])

    monkeypatch.setattr(run, "prompts", prompts)
    monkeypatch.setattr(run.prev, "retry", retry)
    monkeypatch.setattr(run.prev, "grade", lambda *a: dict(outcomes=[True]*3))
    item = dict(id=1, signature="def foo(x):", prompt={"tokens": 1})
    run.task(tmp_path, item, "task", ["public", "private1", "private2"], None, None, None, 242)
    assert calls == [243]*4
