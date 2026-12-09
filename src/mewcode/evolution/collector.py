"""把已有评价登记为学习任务；资格检查和读取均不调用模型。"""

from __future__ import annotations

from collections import Counter
from typing import Protocol

from .model import LearningJob
from .store import EvolutionStore


class EvaluationSource(Protocol):
    def batch(self, batch_id: str) -> dict: ...

    def result(self, run_id: str, *, full: bool = True) -> dict: ...

    def learning_feedback(
        self, run_id: str, *, assessment_revision: int | None = None,
    ) -> dict: ...

    def artifact(self, artifact_id: str, *, offset=0, limit=65536) -> dict: ...

    def timeline(self, run_id: str, **kwargs) -> dict: ...


class LearningCollector:
    def __init__(self, source: EvaluationSource, store: EvolutionStore):
        self.source = source
        self.store = store

    @staticmethod
    def _eligibility(batch: dict, feedback: dict) -> tuple[str, str]:
        manifest = batch.get("manifest", {})
        if (
            batch.get("origin") == "scripted"
            or manifest.get("mode") == "scripted"
            or manifest.get("origin") == "scripted"
            or manifest.get("draft", {}).get("mode") == "scripted"
        ):
            return "skipped", "固定响应演示不作为真实能力学习材料"
        if feedback["availability"] == "withheld":
            return "skipped", "当前数据未开放给学习器"
        if feedback["availability"] == "unavailable":
            return "skipped", "尚无评价结果"
        status = feedback["assessment"].get("status")
        if status == "pending_review":
            return "skipped", "等待人工复核后同步"
        if status not in {"passed", "failed"}:
            return "skipped", "评价无法判定，暂不分析"
        return "pending", "可分析的已判定评测结果"

    def sync_batch(self, batch_id: str) -> dict:
        batch = self.source.batch(batch_id)
        for run in batch["runs"]:
            # 计划中和仍在执行的运行不提前产生学习事项。
            if run["status"] in {"queued", "running", "scoring"}:
                continue
            feedback = self.source.learning_feedback(run["run_id"])
            status, reason = self._eligibility(batch, feedback)
            self.store.register(LearningJob(
                batch_id=batch_id, run_id=run["run_id"],
                assessment_revision=feedback["assessment_revision"],
                source_family=run.get("source_family")
                or run.get("raw", {}).get("source_family") or run["case_id"],
                status=status, reason=reason,
            ))
        return self.list_jobs(batch_id=batch_id)

    def list_jobs(self, *, batch_id=None, status=None) -> dict:
        all_jobs = self.store.jobs(batch_id=batch_id)
        return {
            "jobs": self.store.jobs(batch_id=batch_id, status=status),
            "counts": dict(Counter(j["status"] for j in all_jobs)),
            "source_families": len({j["source_family"] for j in all_jobs}),
        }

    def feedback(self, job_id: str) -> dict:
        job = self.store.job(job_id)
        # 每次消费重新核对用途及最新评价，不凭队列中的旧资格放行。
        batch = self.source.batch(job["batch_id"])
        latest = self.source.learning_feedback(job["run_id"])
        status, reason = self._eligibility(batch, latest)
        if status != "pending":
            raise ValueError(reason)
        if latest["assessment_revision"] != job["assessment_revision"]:
            raise ValueError("该学习任务已被新的评价修订替代")
        return self.source.learning_feedback(
            job["run_id"], assessment_revision=job["assessment_revision"],
        )

    def claim_next(self, *, job_id: str | None = None) -> dict | None:
        for batch_id in {
            j["batch_id"] for j in self.store.jobs(status="pending")
        }:
            self.sync_batch(batch_id)
        while True:
            job = (
                self.store.claim_next(job_id=job_id)
                if job_id is not None else self.store.claim_next()
            )
            if job is None:
                return None
            # 消费者通过 feedback(job_id) 获取材料，再提交结果。
            try:
                self.feedback(job["job_id"])
            except ValueError as exc:
                self.store.skip_claim(job["job_id"], str(exc))
                self.sync_batch(job["batch_id"])
                if job_id is not None:
                    return None
                continue
            return job

    def detail(self, job_id: str) -> dict:
        from .analysis import load_analysis

        job = self.store.job(job_id)
        run = self.source.result(job["run_id"], full=False)
        try:
            feedback = self.feedback(job_id)
            reason = ""
        except ValueError as exc:
            feedback, reason = None, str(exc)
        return {
            "job": job,
            "run": {
                k: run[k]
                for k in ("run_id", "batch_id", "case_id", "variant", "repeat")
            },
            "feedback": feedback,
            "feedback_reason": reason,
            "analysis": load_analysis(self.store, job_id) if feedback else None,
        }
