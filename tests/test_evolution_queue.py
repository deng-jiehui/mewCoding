"""学习队列只引用已判定的公开反馈，不复制评分或触发模型。"""

import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from mewcode.evaluation.service import EvaluationService
from tests.test_evaluation_import import archive


@pytest.fixture
def evaluated(tmp_path):
    service = EvaluationService(tmp_path / "state")
    batch = service.import_batch(archive(tmp_path))
    return service, batch["batch_id"], service.store.runs(batch["batch_id"])


def test_eligibility_and_repeated_sync(evaluated):
    service, batch_id, runs = evaluated
    service.set_learning_role(batch_id, "development")
    for _ in range(2):
        service.learning.sync_batch(batch_id)
    jobs = service.learning.store.jobs(batch_id=batch_id)
    assert len(jobs) == 3
    by_run = {j["run_id"]: j for j in jobs}
    assert [by_run[r["run_id"]]["status"] for r in runs] == [
        "pending", "pending", "skipped",
    ]
    assert "复核" in by_run[runs[2]["run_id"]]["reason"]
    feedback = service.learning.feedback(by_run[runs[0]["run_id"]]["job_id"])
    assert feedback["assessment"]["status"] == "passed"
    assert "assessment" not in by_run[runs[0]["run_id"]]
    assert service.store.calls(batch_id) == 0


@pytest.mark.parametrize("role", ["held_out", "unassigned"])
def test_withheld_feedback_cannot_be_consumed_and_can_be_reopened(
    evaluated, role,
):
    service, batch_id, _ = evaluated
    service.set_learning_role(batch_id, "development")
    original = service.learning.store.jobs(batch_id=batch_id)
    service.set_learning_role(batch_id, role)
    assert all(
        j["status"] == "skipped"
        for j in service.learning.store.jobs(batch_id=batch_id)
    )
    assert service.learning.claim_next() is None
    with pytest.raises(ValueError, match="开放"):
        service.learning.feedback(original[0]["job_id"])
    service.set_learning_role(batch_id, "development")
    reopened = service.learning.store.jobs(batch_id=batch_id)
    assert {j["job_id"] for j in reopened} == {
        j["job_id"] for j in original
    }
    assert sum(j["status"] == "pending" for j in reopened) == 2


def test_revision_replaces_waiting_job_and_feedback_reads_exact_revision(
    evaluated,
):
    service, batch_id, runs = evaluated
    service.set_learning_role(batch_id, "development")
    run_id = runs[0]["run_id"]
    previous = next(
        j for j in service.learning.store.jobs() if j["run_id"] == run_id
    )
    service.assess(run_id, solved=False, reviewer="用户", reason="补充反例")
    jobs = [j for j in service.learning.store.jobs() if j["run_id"] == run_id]
    assert len(jobs) == 2
    assert {j["assessment_revision"]: j["status"] for j in jobs} == {
        1: "superseded", 2: "pending",
    }
    assert len({j["source_family"] for j in jobs}) == 1
    assert service.learning_feedback(
        run_id, assessment_revision=1,
    )["assessment"]["status"] == "passed"
    current = service.learning_feedback(run_id)
    assert current["assessment"]["status"] == "failed"
    with pytest.raises(KeyError):
        service.learning_feedback(run_id, assessment_revision=99)
    with pytest.raises(ValueError, match="替代"):
        service.learning.feedback(previous["job_id"])


def test_unavailable_missing_assessment_and_scripted_are_skipped(evaluated):
    service, batch_id, runs = evaluated
    service.set_learning_role(batch_id, "development")
    service.store.assess(runs[0]["run_id"], {
        "revision": 2, "status": "unavailable", "solved": None,
    })
    unassessed = {**runs[1], "run_id": "without-assessment"}
    service.store.put_run(unassessed, 3)
    service.learning.sync_batch(batch_id)
    latest = {
        j["run_id"]: j for j in reversed(service.learning.store.jobs())
        if j["status"] != "superseded"
    }
    assert "无法判定" in latest[runs[0]["run_id"]]["reason"]
    assert latest["without-assessment"]["status"] == "skipped"
    assert "评价" in latest["without-assessment"]["reason"]
    batch = service.store.batch(batch_id)
    batch["origin"] = "scripted"
    service.store.update_batch(batch)
    service.learning.sync_batch(batch_id)
    assert all(
        "固定响应" in j["reason"]
        for j in service.learning.store.jobs() if j["status"] == "skipped"
    )


def test_serial_claim_persists_running_and_no_automatic_retry(evaluated):
    service, batch_id, _ = evaluated
    service.set_learning_role(batch_id, "development")
    with ThreadPoolExecutor(max_workers=4) as pool:
        claimed = list(pool.map(
            lambda _: service.learning.claim_next(), range(4),
        ))
    assert sum(j is not None for j in claimed) == 1
    running = next(j for j in claimed if j)
    restarted = EvaluationService(service.store.root)
    saved = restarted.learning.store.job(running["job_id"])
    assert saved["status"] == "running"
    assert restarted.learning.claim_next() is None
    restarted.learning.store.finish(running["job_id"], error="分析结果未知")
    restarted.learning.sync_batch(batch_id)
    saved = restarted.learning.store.job(running["job_id"])
    assert saved["status"] == "failed"
    second = restarted.learning.claim_next()
    assert second and second["job_id"] != running["job_id"]
    restarted.learning.store.finish(second["job_id"])
    assert restarted.learning.store.job(second["job_id"])["result_ref"] is None
    saved = restarted.learning.store.job(second["job_id"])
    assert saved["status"] == "completed"
    with pytest.raises(ValueError):
        restarted.learning.store.finish(second["job_id"])


def test_completed_analysis_is_retained_after_new_review(evaluated):
    service, batch_id, _ = evaluated
    service.set_learning_role(batch_id, "development")
    job = service.learning.claim_next()
    service.learning.store.finish(job["job_id"], result_ref="lesson-1")
    service.assess(job["run_id"], solved=False, reviewer="用户", reason="结论修正")
    saved = service.learning.store.job(job["job_id"])
    assert saved["status"] == "completed" and saved["result_ref"] == "lesson-1"
    assert any(
        j["run_id"] == job["run_id"] and j["assessment_revision"] == 2
        and j["status"] == "pending"
        for j in service.learning.store.jobs()
    )


def test_failed_analysis_keeps_error_when_assessment_is_revised(evaluated):
    service, batch_id, _ = evaluated
    service.set_learning_role(batch_id, "development")
    job = service.learning.claim_next()
    service.learning.store.finish(job["job_id"], error="响应中断，结果未知")
    service.assess(
        job["run_id"], solved=True, reviewer="用户", reason="补充复核",
    )
    retained = service.learning.store.job(job["job_id"])
    assert retained["status"] == "failed"
    assert retained["reason"] == "响应中断，结果未知"


def test_repeated_runs_share_source_family(evaluated):
    service, batch_id, runs = evaluated
    run = {**runs[0], "run_id": "repeat-run", "repeat": 2}
    service.store.put_run(run, 3)
    service.store.assess(
        run["run_id"], service.result(runs[0]["run_id"])["assessment"],
    )
    service.set_learning_role(batch_id, "development")
    jobs = service.learning.store.jobs()
    assert len(jobs) == 4
    assert len({j["source_family"] for j in jobs}) == 3


def test_review_unblocks_verdict_and_revokes_unfinished_work(evaluated):
    service, batch_id, runs = evaluated
    service.set_learning_role(batch_id, "development")
    run_id = runs[2]["run_id"]
    service.assess(run_id, solved=True, reviewer="用户", reason="复核材料完整")
    jobs = [j for j in service.learning.store.jobs() if j["run_id"] == run_id]
    assert {j["assessment_revision"]: j["status"] for j in jobs} == {
        1: "superseded", 2: "pending",
    }
    running = service.learning.claim_next()
    service.set_learning_role(batch_id, "held_out")
    with pytest.raises(ValueError, match="开放"):
        service.learning.feedback(running["job_id"])
    assert service.learning.store.job(running["job_id"])["status"] == "running"


def test_delayed_old_sync_does_not_revive_superseded_revision(evaluated):
    from mewcode.evolution.model import LearningJob

    service, batch_id, runs = evaluated
    service.set_learning_role(batch_id, "development")
    run_id = runs[0]["run_id"]
    service.assess(run_id, solved=False, reviewer="用户", reason="修正")
    late = service.learning.store.register(LearningJob(
        batch_id=batch_id, run_id=run_id, assessment_revision=1,
        source_family=runs[0]["case_id"], status="pending",
    ))
    assert late["status"] == "superseded"


def test_stale_claim_is_released_if_learning_access_changes(
    evaluated, monkeypatch,
):
    service, batch_id, runs = evaluated
    service.set_learning_role(batch_id, "development")
    run_id = runs[0]["run_id"]
    batch = service.store.batch(batch_id)
    original_claim = service.learning.store.claim_next

    def revoke_after_claim():
        job = original_claim()
        batch["learning_role"] = "held_out"
        service.store.update_batch(batch)
        return job

    monkeypatch.setattr(
        service.learning.store, "claim_next", revoke_after_claim,
    )
    assert service.learning.claim_next() is None
    job = next(
        j for j in service.learning.store.jobs() if j["run_id"] == run_id
    )
    assert job["status"] == "skipped"
    assert "开放" in job["reason"]


def test_invalid_first_claim_does_not_hide_other_pending_work(
    evaluated, monkeypatch,
):
    service, batch_id, _ = evaluated
    service.set_learning_role(batch_id, "development")
    read_feedback = service.learning.feedback
    changed = False

    def revise_before_read(job_id):
        nonlocal changed
        if not changed:
            changed = True
            job = service.learning.store.job(job_id)
            service.assess(
                job["run_id"], solved=False,
                reviewer="用户", reason="领取后更新评价",
            )
        return read_feedback(job_id)

    monkeypatch.setattr(service.learning, "feedback", revise_before_read)
    claimed = service.learning.claim_next()
    assert claimed is not None
    assert read_feedback(claimed["job_id"])["assessment_revision"] == (
        claimed["assessment_revision"]
    )


def test_reopened_unconsumed_job_does_not_keep_previous_attempt_times(
    evaluated,
):
    service, batch_id, _ = evaluated
    service.set_learning_role(batch_id, "development")
    job = service.learning.claim_next()
    service.learning.store.skip_claim(job["job_id"], "读取前暂停")
    service.learning.sync_batch(batch_id)
    pending = service.learning.store.job(job["job_id"])
    assert pending["status"] == "pending"
    assert pending["started_at"] is None
    assert pending["ended_at"] is None
    running = service.learning.claim_next()
    assert running["job_id"] == job["job_id"]
    assert running["started_at"] and running["ended_at"] is None


def test_recovery_backfills_finished_local_batch_with_no_queue_records(
    evaluated,
):
    service, batch_id, runs = evaluated
    service.set_learning_role(batch_id, "development")
    batch = service.store.batch(batch_id)
    batch["origin"] = "real"
    service.store.update_batch(batch)
    original = [service.result(r["run_id"], full=False) for r in runs]
    # 模拟成绩已提交，学习同步前两个进程均退出。
    with service.store.connect() as db:
        db.execute("DELETE FROM learning_jobs WHERE batch_id=?", (batch_id,))
    restarted = EvaluationService(service.store.root)
    restarted.recover()
    jobs = restarted.learning.store.jobs(batch_id=batch_id)
    assert len(jobs) == 3
    assert sum(j["status"] == "pending" for j in jobs) == 2
    assert original == [
        restarted.result(r["run_id"], full=False) for r in runs
    ]


def test_feedback_and_queue_use_same_imported_source_family(tmp_path):
    source = archive(tmp_path)
    path = source / "results.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    for row in rows:
        row["source_family"] = "shared-upstream-issue"
    path.write_text(json.dumps(rows), encoding="utf-8")
    service = EvaluationService(tmp_path / "state")
    batch = service.import_batch(source)
    service.set_learning_role(batch["batch_id"], "development")
    jobs = service.learning.store.jobs()
    assert {j["source_family"] for j in jobs} == {"shared-upstream-issue"}
    for job in jobs:
        feedback = service.learning_feedback(job["run_id"])
        assert feedback["task"]["source_family"] == job["source_family"]


def test_imported_native_scripted_manifest_is_not_learning_material(evaluated):
    service, batch_id, _ = evaluated
    batch = service.store.batch(batch_id)
    batch["manifest"] = {"origin": "scripted", "draft": {"mode": "scripted"}}
    service.store.update_batch(batch)
    service.set_learning_role(batch_id, "development")
    assert all(
        j["status"] == "skipped" and "固定响应" in j["reason"]
        for j in service.learning.store.jobs()
    )


def test_imported_scripted_archive_stays_excluded(evaluated):
    service, batch_id, _ = evaluated
    batch = service.store.batch(batch_id)
    batch["manifest"]["mode"] = "scripted"
    service.store.update_batch(batch)
    service.set_learning_role(batch_id, "development")
    assert all(
        j["status"] == "skipped" and "固定响应" in j["reason"]
        for j in service.learning.store.jobs()
    )


async def test_local_batch_finish_collects_without_learning_calls(tmp_path):
    from mewcode.evaluation.model import BatchDraft
    from mewcode.evaluation.worker import run_batch

    service = EvaluationService(tmp_path / "state")
    batch = service.plan(BatchDraft(
        case_ids=["repair-alias"], max_total_calls=24,
    ))
    await run_batch(service.store.root, batch["batch_id"])
    assert service.batch(batch["batch_id"])["status"] == "completed"
    jobs = service.learning.store.jobs(batch_id=batch["batch_id"])
    assert len(jobs) == 2
    assert all(
        j["status"] == "skipped" and "固定响应" in j["reason"] for j in jobs
    )


def test_queue_http_and_revision_readback(tmp_path):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    from mewcode.evaluation.web import create_app

    with TestClient(create_app(tmp_path / "state")) as client:
        batch_id = client.post(
            "/api/imports", json={"path": str(archive(tmp_path))},
        ).json()["batch_id"]
        synced = client.post(f"/api/batches/{batch_id}/learning-sync")
        synced.raise_for_status()
        client.post(
            f"/api/batches/{batch_id}/learning-role",
            json={"role": "development"},
        ).raise_for_status()
        listing = client.get(f"/api/learning/jobs?batch_id={batch_id}").json()
        assert len(listing["jobs"]) == 3
        assert listing["counts"] == {"pending": 2, "skipped": 1}
        assert listing["source_families"] == 3
        response = client.get("/api/learning/jobs?status=pending")
        pending = response.json()["jobs"]
        assert len(pending) == 2
        job = pending[0]
        detail = client.get("/api/learning/jobs/" + job["job_id"]).json()
        assert detail["job"]["result_ref"] is None
        assert detail["run"]["run_id"] == job["run_id"]
        assert detail["feedback"]["assessment_revision"] == 1
        client.post(f"/api/runs/{job['run_id']}/assessments", json={
            "solved": False, "reviewer": "用户", "reason": "新判断",
        }).raise_for_status()
        old = client.get(
            f"/api/runs/{job['run_id']}/learning-feedback"
            "?assessment_revision=1",
        ).json()
        assert old["assessment_revision"] == 1
        assert client.get("/api/learning/jobs/not-found").status_code == 404
        assert client.get("/api/learning/jobs?status=bogus").status_code == 400
        assert "学习任务" in client.get("/").text
