"""只接受评测器导出的精确补丁。脱离原模型复核是否解决问题。"""

import json
from dataclasses import asdict

import pytest

from mewcode.evaluation.verified.cases import CASES, Case
from mewcode.evaluation.verified.driver import make_patch

A, B = "django/core/a.py", "django/b.py"


@pytest.mark.parametrize(
    "before,after",
    [
        (b"", b"new\n"),
        (b"ab\n", b""),
        (b"before", b"after"),
        (b"before", b"before\n"),
        (b"before\n", b"before"),
        (b"line\r\n", b"line\n"),
        (b"-- a/filename\n", b"++ b/filename\n"),
        (b"old\n" + b".\n" * 20 + b"old\n", b"new\n" + b".\n" * 20 + b"new\n"),
    ],
)
def test_replay_multiple_files_and_hunks(before, after):
    from mewcode.evaluation.horizon.replay_verified import restore

    base = {A: before, B: b"old\n", "tests/test_public.py": b""}
    changes = {B: "行末".encode(), A: after}
    assert restore(base, make_patch(base, changes)) == changes
    assert restore(base, "") == {}


@pytest.mark.parametrize(
    "change",
    [
        lambda patch: patch.replace("django/b.py", "../hidden.py"),
        lambda patch: patch.replace("django/b.py", "tests/test_b.py"),
        lambda patch: patch.replace("b/django/b.py", "b/django/b2.py"),
        lambda patch: patch.replace("old", "missing"),
        lambda patch: patch.replace("@@ -1", "@@ -3"),
        lambda patch: patch.replace("+1 @@", "+2 @@"),
        lambda patch: patch + patch,
        lambda patch: patch + "extraneous\n",
        lambda patch: patch[:-3],
    ],
)
def test_reject_noncanonical_or_untrusted_patch(change):
    from mewcode.evaluation.horizon.replay_verified import restore

    base = {B: b"old\n", "tests/test_b.py": b"old\n"}
    with pytest.raises(ValueError):
        restore(base, change(make_patch(base, {B: b"new\n"})))


def make_run(tmp_path, monkeypatch):
    from mewcode.evaluation.horizon import replay_verified as report

    name, pin = next(iter(CASES.items()))
    task = Case(
        name,
        pin,
        {"FAIL_TO_PASS": '["new test"]', "PASS_TO_PASS": '["old test"]'},
        {A: b"broken\n"},
        {},
    )
    changed = {A: b"working\n"}
    patch = make_patch(task.base, changed)
    folder = tmp_path / "batch"
    (folder / name).mkdir(parents=True)
    manifest = {
        "policy_version": "swe-verified-django-local-1",
        "cases": {name: asdict(pin)},
        "image": "sha256:" + "2" * 64,
        "runtime_sha256": "3" * 64,
        "evaluator_sha256": "4" * 64,
        "model": "m",
        "group": "auto",
        "temperature": 0,
        "max_calls": 3,
        "task_calls": 3,
        "worker_rounds": 1,
        "timeout": 600,
        "max_tokens": 1200,
        "context_window": 5000,
    }
    score = {
        "fixed": 1,
        "preserved": 1,
        "exit_code": 0,
        "missing": 0,
        "fail_to_pass": 1,
        "pass_to_pass": 1,
        "resolved": True,
    }
    candidate = {
        "case_id": name,
        "case_sha256": pin.record,
        "group": "auto",
        "artifact_path": name,
        "requests": 1,
        "calls": [{"number": 1}],
        "accepted": False,
        "changed_files": [A],
        "score": dict(score),
        "stop_reason": "budget",
        "completed": False,
    }
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (folder / "results.json").write_text(json.dumps([candidate]), encoding="utf-8")
    prediction = {"instance_id": name, "model_name_or_path": "m", "model_patch": patch}
    (folder / "predictions.jsonl").write_text(json.dumps(prediction), encoding="utf-8")
    (folder / name / "model.patch").write_bytes(patch.encode())

    def grade(actual, edits, image):
        assert edits == changed
        assert actual == task
        return score

    monkeypatch.setattr(report, "grade", grade)
    monkeypatch.setattr(report, "resolve_image", lambda image: image)
    monkeypatch.setattr(Case, "load", lambda root, ident: task)
    return folder, candidate


def test_replay_scores_patch_even_if_not_delivered_in_time(tmp_path, monkeypatch):
    from mewcode.evaluation.horizon.replay_verified import replay

    folder, row = make_run(tmp_path, monkeypatch)
    result = replay(folder, tmp_path)
    assert result["identical"]
    assert result["resolved"] == 1 and result["accepted"] == 0
    row["score"]["fixed"] = 0
    (folder / "results.json").write_text(json.dumps([row]), encoding="utf-8")
    assert not replay(folder, tmp_path)["identical"]


@pytest.mark.parametrize("item", ["calls", "accepted", "file", "rows", "missing"])
def test_replay_validates_all_artifacts(item, tmp_path, monkeypatch):
    from mewcode.evaluation.horizon.replay_verified import replay

    folder, row = make_run(tmp_path, monkeypatch)
    rows = [row]
    if item == "calls":
        row["calls"][0]["number"] = 0
    elif item == "accepted":
        row["accepted"] = True
    elif item == "file":
        (folder / row["case_id"] / "model.patch").write_bytes(b"")
    elif item == "rows":
        rows.append(row)
    else:
        (folder / "predictions.jsonl").write_bytes(b"")
    (folder / "results.json").write_text(json.dumps(rows), encoding="utf-8")
    with pytest.raises(ValueError):
        replay(folder, tmp_path)


@pytest.mark.parametrize(
    "field", ["temperature", "task_calls", "context_window", "evaluator_sha256"]
)
def test_pair_rejects_different_environments_before_grading(
    tmp_path, monkeypatch, field
):
    from mewcode.evaluation.horizon.replay_verified import compare

    a, _ = make_run(tmp_path / "a", monkeypatch)
    b, _ = make_run(tmp_path / "b", monkeypatch)
    path = b / "manifest.json"
    document = json.loads(path.read_bytes())
    document[field] = "1" * 64 if field == "evaluator_sha256" else 1
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ValueError, match="不同"):
        compare(a, b, tmp_path)


def test_replay_preserves_both_sides_for_comparison(tmp_path, monkeypatch):
    from mewcode.evaluation.horizon.replay_verified import compare

    a, _ = make_run(tmp_path / "a", monkeypatch)
    b, _ = make_run(tmp_path / "b", monkeypatch)
    result = compare(a, b, tmp_path)
    assert result["identical"]
    assert result["before"]["fixed"] == 1 and result["after"]["preserved"] == 1


def test_trial_report_separates_token_cost_unknown_usage_and_no_patch(
    tmp_path, monkeypatch
):
    from mewcode.evaluation.horizon.replay_verified import replay
    from mewcode.evaluation.horizon.study import _verified

    folder, row = make_run(tmp_path, monkeypatch)
    row["elapsed"] = 123.45
    row["calls"][0].update(
        input_tokens=500, output_tokens=33, cache_read_input_tokens=4
    )
    row["calls"].append({"number": 2, "status": "timeout"})
    row["requests"] = 2
    row["usage"] = {
        "input_tokens": 500,
        "output_tokens": 33,
        "cache_read_input_tokens": 4,
    }
    (folder / "results.json").write_text(json.dumps([row]), encoding="utf-8")
    report = replay(folder, tmp_path)
    assert report["input_tokens"] == 500 and report["output_tokens"] == 33
    assert report["cache_read_input_tokens"] == 4 and report["usage_missing"] == 1
    assert report["elapsed"] == 123.45 and report["with_patch"] == 1
    assert report["cases"][0]["changed_files"] == [A]
    panel = _verified("测评", "", {"before": report, "after": report}).panel(1)
    assert "未回报用量" in panel and "123.45" in panel and "有补丁" in panel
    assert "500" in panel and "33" in panel


@pytest.mark.parametrize(
    "key,value",
    [("input_tokens", True), ("output_tokens", -1), ("seconds", float("inf"))],
)
def test_ill_formed_or_negative_usage_is_not_a_cost_saving(
    tmp_path, monkeypatch, key, value
):
    from mewcode.evaluation.horizon.replay_verified import replay

    folder, row = make_run(tmp_path, monkeypatch)
    row["calls"][0][key] = value
    (folder / "results.json").write_text(json.dumps([row]), encoding="utf-8")
    with pytest.raises(ValueError):
        replay(folder, tmp_path)


def test_replay_reports_worker_handoffs_separately_from_success(tmp_path, monkeypatch):
    from mewcode.evaluation.horizon.replay_verified import replay
    from mewcode.evaluation.horizon.study import _verified

    folder, row = make_run(tmp_path, monkeypatch)
    original = replay(folder, tmp_path)
    assert original["collaboration"] is None
    row["coordination"] = {
        "mode": "parallel",
        "workers": [
            {"role": "research-1", "status": "completed", "verified_findings": 2},
            {"role": "research-2", "status": "timeout"},
            {"role": "review", "status": "completed", "verified_findings": 0},
        ],
    }
    (folder / "results.json").write_text(json.dumps([row]), encoding="utf8")
    result = replay(folder, tmp_path)
    assert result["collaboration"] == {
        "workers": 3,
        "completed": 2,
        "findings": 2,
        "reviews": 1,
        "reviews_completed": 1,
    }
    assert result["accepted"] == original["accepted"] == 0
    table = _verified("a", "b", {"before": original, "after": result})
    assert ("调查与复核正常结束", "未记录", "2 / 3") in table.rows
    assert ("复核正常结束", "未记录", "1 / 1") in table.rows
    assert ("核实的行引用", "未记录", 2) in table.rows
    # 旧版本最多处理五条引用，不能用后续提示收紧的条数否定历史批次。
    row["coordination"]["workers"][0]["verified_findings"] = 5
    (folder / "results.json").write_text(json.dumps([row]), encoding="utf8")
    assert replay(folder, tmp_path)["collaboration"]["findings"] == 5


@pytest.mark.parametrize("count", [-1, True, "1", 6])
def test_replay_rejects_invalid_evidence_counts(tmp_path, monkeypatch, count):
    from mewcode.evaluation.horizon.replay_verified import replay

    folder, row = make_run(tmp_path, monkeypatch)
    row["coordination"] = {
        "mode": "parallel",
        "workers": [
            {"role": "review", "status": "completed", "verified_findings": count}
        ],
    }
    (folder / "results.json").write_text(json.dumps([row]), encoding="utf8")
    with pytest.raises(ValueError):
        replay(folder, tmp_path)


def test_mismatch_keeps_the_first_record_and_the_recomputed_score(
    tmp_path, monkeypatch
):
    from mewcode.evaluation.horizon.replay_verified import replay

    folder, row = make_run(tmp_path, monkeypatch)
    row["score"].update(missing=1, preserved=0)
    (folder / "results.json").write_text(json.dumps([row]), encoding="utf-8")
    result = replay(folder, tmp_path)
    assert not result["identical"]
    item = result["cases"][0]
    from mewcode.evaluation.horizon.study import _verified

    assert item["missing"] == 0 and item["preserved"] == 1
    other = {**result, "cases": [{**item, "identical": True, "differences": {}}]}
    table = _verified("试验", "", {"before": result, "after": other})
    assert (
        row["case_id"] + " · 首判 → 复判",
        "缺失 1 → 0，保留 0 → 1",
        "一致",
    ) in table.rows
    assert item["differences"] == {
        "missing": {"recorded": 1, "replayed": 0},
        "preserved": {"recorded": 0, "replayed": 1},
    }


def test_django_second_policy_is_replayable_but_never_compared_to_the_first(
    tmp_path, monkeypatch
):
    from mewcode.evaluation.horizon.replay_verified import compare, replay

    a, _ = make_run(tmp_path / "first", monkeypatch)
    b, _ = make_run(tmp_path / "second", monkeypatch)
    meta = b / "manifest.json"
    fields = json.loads(meta.read_bytes())
    fields["policy_version"] = "swe-verified-django-local-2"
    meta.write_text(json.dumps(fields), encoding="utf-8")
    assert replay(b, tmp_path)["identical"]
    with pytest.raises(ValueError, match="不同"):
        compare(a, b, tmp_path)
