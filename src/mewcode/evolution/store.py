"""SQLite 学习队列：唯一来源修订、串行领取和处理结果索引。"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from .model import JOB_STATUSES, LearningJob, utc_now


class EvolutionStore:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "index.sqlite"
        with self.connect() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS learning_jobs (
                    job_id TEXT PRIMARY KEY,
                    batch_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    assessment_revision INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    data TEXT NOT NULL,
                    UNIQUE(run_id, assessment_revision)
                );
                CREATE INDEX IF NOT EXISTS learning_jobs_batch
                    ON learning_jobs(batch_id);
                CREATE INDEX IF NOT EXISTS learning_jobs_status
                    ON learning_jobs(status);
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=20)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _update(db, job):
        job["updated_at"] = utc_now()
        db.execute(
            "UPDATE learning_jobs SET status=?, data=? WHERE job_id=?",
            (
                job["status"], json.dumps(job, ensure_ascii=False),
                job["job_id"],
            ),
        )

    def register(self, candidate: LearningJob) -> dict:
        """重复同步只更新资格，不重新派发已开始、已完成或失败的分析。"""
        job = candidate.model_dump()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            latest = db.execute(
                "SELECT MAX(assessment_revision) FROM learning_jobs "
                "WHERE run_id=?",
                (job["run_id"],),
            ).fetchone()[0]
            if latest is not None and latest > job["assessment_revision"]:
                job.update(
                    status="superseded", reason="已被新的评价修订替代",
                    ended_at=utc_now(),
                )
            for row in db.execute(
                "SELECT data FROM learning_jobs WHERE run_id=? "
                "AND assessment_revision<? "
                "AND status IN ('pending','skipped')",
                (job["run_id"], job["assessment_revision"]),
            ).fetchall():
                previous = json.loads(row[0])
                previous.update(
                    status="superseded", reason="已被新的评价修订替代",
                    ended_at=utc_now(),
                )
                self._update(db, previous)
            existing = db.execute(
                "SELECT data FROM learning_jobs WHERE run_id=? "
                "AND assessment_revision=?",
                (job["run_id"], job["assessment_revision"]),
            ).fetchone()
            if existing:
                existing = json.loads(existing[0])
                if existing["status"] in {"pending", "skipped"}:
                    if (
                        existing["status"] == "skipped"
                        and job["status"] == "pending"
                    ):
                        existing.update(started_at=None, ended_at=None)
                    existing.update(status=job["status"], reason=job["reason"])
                    self._update(db, existing)
                return existing
            db.execute(
                "INSERT INTO learning_jobs VALUES(?,?,?,?,?,?)",
                (
                    job["job_id"], job["batch_id"], job["run_id"],
                    job["assessment_revision"], job["status"],
                    json.dumps(job, ensure_ascii=False),
                ),
            )
        return job

    def job(self, job_id: str) -> dict:
        with self.connect() as db:
            row = db.execute(
                "SELECT data FROM learning_jobs WHERE job_id=?", (job_id,),
            ).fetchone()
        if row is None:
            raise KeyError(job_id)
        return json.loads(row[0])

    def jobs(self, *, batch_id: str | None = None, status: str | None = None):
        if status is not None and status not in JOB_STATUSES:
            raise ValueError("未知学习任务状态")
        clauses, values = [], []
        for field, value in (("batch_id", batch_id), ("status", status)):
            if value is not None:
                clauses.append(f"{field}=?")
                values.append(value)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self.connect() as db:
            return [
                json.loads(row[0]) for row in db.execute(
                    "SELECT data FROM learning_jobs" + where
                    + " ORDER BY rowid DESC",
                    values,
                )
            ]

    def claim_next(self, *, job_id: str | None = None) -> dict | None:
        """只允许一个分析中任务；重启不会自动重发结果未知的工作。"""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute(
                "SELECT 1 FROM learning_jobs WHERE status='running' LIMIT 1",
            ).fetchone():
                return None
            where = " AND job_id=?" if job_id is not None else ""
            row = db.execute(
                "SELECT data FROM learning_jobs WHERE status='pending' "
                + where + " ORDER BY rowid LIMIT 1",
                (job_id,) if job_id is not None else (),
            ).fetchone()
            if row is None:
                return None
            job = json.loads(row[0])
            job.update(
                status="running", reason="已领取，等待分析结果",
                started_at=utc_now(), ended_at=None,
            )
            self._update(db, job)
        return job

    def finish(
        self, job_id: str, *, result_ref: str | None = None,
        error: str | None = None,
    ) -> dict:
        """没有可提炼经验也是完成；失败不自动重新入队。"""
        if error is not None and (not error.strip() or result_ref is not None):
            raise ValueError("分析失败需给出原因，不能同时提交成功结果")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT data FROM learning_jobs WHERE job_id=?", (job_id,),
            ).fetchone()
            if row is None:
                raise KeyError(job_id)
            job = json.loads(row[0])
            if job["status"] != "running":
                raise ValueError("只有分析中任务可以提交结果")
            job.update(
                status="failed" if error else "completed",
                reason=error or (
                    "已完成分析" if result_ref else "分析完成，未生成经验"
                ),
                result_ref=result_ref, ended_at=utc_now(),
            )
            self._update(db, job)
        return job

    def skip_claim(self, job_id: str, reason: str) -> dict:
        """读取前发现权限变化时释放领取状态，不伪装成分析失败。"""
        if not reason.strip():
            raise ValueError("跳过任务需要记录原因")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT data FROM learning_jobs WHERE job_id=?", (job_id,),
            ).fetchone()
            if row is None:
                raise KeyError(job_id)
            job = json.loads(row[0])
            if job["status"] != "running":
                raise ValueError("只有分析中任务可以在读取前跳过")
            job.update(status="skipped", reason=reason, ended_at=utc_now())
            self._update(db, job)
        return job
