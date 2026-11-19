"""SQLite 索引、追加评价和共享请求额度；大正文留在原文件。"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from .model import utc_now


class EvaluationStore:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "index.sqlite"
        with self.connect() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS batches (
                    id TEXT PRIMARY KEY, source TEXT UNIQUE, data TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY, batch_id TEXT NOT NULL,
                    ordinal INTEGER NOT NULL, data TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS assessments (
                    run_id TEXT NOT NULL, revision INTEGER NOT NULL,
                    data TEXT NOT NULL, PRIMARY KEY(run_id, revision)
                );
                CREATE TABLE IF NOT EXISTS artifacts (
                    id TEXT PRIMARY KEY, run_id TEXT NOT NULL,
                    data TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS requests (
                    run_id TEXT NOT NULL, call INTEGER NOT NULL,
                    created_at TEXT NOT NULL, PRIMARY KEY(run_id, call)
                );
                CREATE INDEX IF NOT EXISTS runs_batch ON runs(batch_id);
                CREATE INDEX IF NOT EXISTS artifacts_run ON artifacts(run_id);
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

    def put_batch(self, data: dict, source: str | None = None):
        with self.connect() as db:
            db.execute(
                "INSERT INTO batches VALUES(?,?,?)",
                (
                    data["batch_id"],
                    source,
                    json.dumps(data, ensure_ascii=False),
                ),
            )

    def batch(self, batch_id: str) -> dict:
        with self.connect() as db:
            row = db.execute(
                "SELECT data FROM batches WHERE id=?", (batch_id,)
            ).fetchone()
        if row is None:
            raise KeyError(batch_id)
        return json.loads(row["data"])

    def update_batch(self, data: dict):
        with self.connect() as db:
            db.execute(
                "UPDATE batches SET data=? WHERE id=?",
                (
                    json.dumps(data, ensure_ascii=False),
                    data["batch_id"],
                ),
            )

    def batches(self) -> list[dict]:
        with self.connect() as db:
            return [
                json.loads(row[0])
                for row in db.execute(
                    "SELECT data FROM batches ORDER BY rowid DESC",
                )
            ]

    def import_archive(
        self, batch: dict, runs: list[dict], artifacts: list[dict]
    ):
        """验证完成后一次提交，失败不会留下不可重试的半批导入。"""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT data FROM batches WHERE id=?", (batch["batch_id"],)
            ).fetchone()
            if existing:
                return json.loads(existing[0])
            db.execute(
                "INSERT INTO batches VALUES(?,?,?)",
                (
                    batch["batch_id"],
                    batch["source_path"],
                    json.dumps(batch, ensure_ascii=False),
                ),
            )
            for ordinal, record in enumerate(runs):
                run, assessment = record["run"], record["assessment"]
                db.execute(
                    "INSERT INTO runs VALUES(?,?,?,?)",
                    (
                        run["run_id"],
                        batch["batch_id"],
                        ordinal,
                        json.dumps(run, ensure_ascii=False),
                    ),
                )
                db.execute(
                    "INSERT INTO assessments VALUES(?,?,?)",
                    (
                        run["run_id"],
                        1,
                        json.dumps(assessment, ensure_ascii=False),
                    ),
                )
            for artifact in artifacts:
                db.execute(
                    "INSERT INTO artifacts VALUES(?,?,?)",
                    (
                        artifact["artifact_id"],
                        artifact["run_id"],
                        json.dumps(artifact, ensure_ascii=False),
                    ),
                )
        return batch

    def put_run(self, data: dict, ordinal: int):
        with self.connect() as db:
            db.execute(
                "INSERT INTO runs VALUES(?,?,?,?)",
                (
                    data["run_id"],
                    data["batch_id"],
                    ordinal,
                    json.dumps(data, ensure_ascii=False),
                ),
            )

    def update_run(self, data: dict):
        with self.connect() as db:
            db.execute(
                "UPDATE runs SET data=? WHERE id=?",
                (
                    json.dumps(data, ensure_ascii=False),
                    data["run_id"],
                ),
            )

    def run(self, run_id: str) -> dict:
        with self.connect() as db:
            row = db.execute(
                "SELECT data FROM runs WHERE id=?", (run_id,)
            ).fetchone()
        if row is None:
            raise KeyError(run_id)
        return json.loads(row[0])

    def runs(self, batch_id: str) -> list[dict]:
        with self.connect() as db:
            return [
                json.loads(row[0])
                for row in db.execute(
                    "SELECT data FROM runs WHERE batch_id=? ORDER BY ordinal",
                    (batch_id,),
                )
            ]

    def assess(self, run_id: str, assessment: dict) -> dict:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            revision = db.execute(
                "SELECT COALESCE(MAX(revision),0)+1 FROM assessments WHERE run_id=?",
                (run_id,),
            ).fetchone()[0]
            assessment = {**assessment, "revision": revision}
            db.execute(
                "INSERT INTO assessments VALUES(?,?,?)",
                (
                    run_id,
                    revision,
                    json.dumps(assessment, ensure_ascii=False),
                ),
            )
        return assessment

    def assessments(self, run_id: str) -> list[dict]:
        with self.connect() as db:
            return [
                json.loads(row[0])
                for row in db.execute(
                    "SELECT data FROM assessments WHERE run_id=? ORDER BY revision",
                    (run_id,),
                )
            ]

    def register_artifact(self, data: dict):
        with self.connect() as db:
            db.execute(
                "INSERT INTO artifacts VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data",
                (
                    data["artifact_id"],
                    data["run_id"],
                    json.dumps(data, ensure_ascii=False),
                ),
            )

    def artifacts(self, run_id: str) -> list[dict]:
        with self.connect() as db:
            return [
                json.loads(row[0])
                for row in db.execute(
                    "SELECT data FROM artifacts WHERE run_id=? ORDER BY rowid",
                    (run_id,),
                )
            ]

    def artifact(self, artifact_id: str) -> dict:
        with self.connect() as db:
            row = db.execute(
                "SELECT data FROM artifacts WHERE id=?", (artifact_id,)
            ).fetchone()
        if row is None:
            raise KeyError(artifact_id)
        return json.loads(row[0])

    def acquire_request(self, run_id: str, call: int):
        """同一事务检查批次和单题额度，所有请求在发送前登记。"""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            run = json.loads(
                db.execute(
                    "SELECT data FROM runs WHERE id=?",
                    (run_id,),
                ).fetchone()[0]
            )
            batch = json.loads(
                db.execute(
                    "SELECT data FROM batches WHERE id=?",
                    (run["batch_id"],),
                ).fetchone()[0]
            )
            total = db.execute(
                "SELECT COUNT(*) FROM requests q JOIN runs r ON q.run_id=r.id "
                "WHERE r.batch_id=?",
                (run["batch_id"],),
            ).fetchone()[0]
            own = db.execute(
                "SELECT COUNT(*) FROM requests WHERE run_id=?", (run_id,)
            ).fetchone()[0]
            if batch["status"] != "running":
                raise RuntimeError("批次已停止")
            if (
                own >= batch["draft"]["max_calls_per_run"]
                or total >= batch["draft"]["max_total_calls"]
            ):
                raise RuntimeError("评测请求额度已用完")
            db.execute(
                "INSERT INTO requests VALUES(?,?,?)", (run_id, call, utc_now())
            )

    def calls(self, batch_id: str) -> int:
        with self.connect() as db:
            return db.execute(
                "SELECT COUNT(*) FROM requests q JOIN runs r ON q.run_id=r.id "
                "WHERE r.batch_id=?",
                (batch_id,),
            ).fetchone()[0]
