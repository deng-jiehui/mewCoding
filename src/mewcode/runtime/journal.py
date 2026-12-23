"""工具执行日志。每次状态变更只执行一条原子写语句，工具执行期间不持锁。"""

import asyncio
import hashlib
import json
import os
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiosqlite

from .execution import ExecutionRecord, ExecutionStatus, OutcomeStatus


class RequestConflict(ValueError):
    """同一 operation_id 绑定了不同的请求。"""


class InvalidTransition(RuntimeError):
    """当前记录不允许这次状态变更。"""


@dataclass(frozen=True)
class Claim:
    acquired: bool
    record: ExecutionRecord


def request_hash(
    tool_name: str, arguments: dict[str, Any], cwd: Path, *, path_param: str | None = None
) -> str:
    """只规范化工具声明的路径。保留 ..，避免跨符号链接误合并。"""
    root = cwd.absolute()
    args = arguments.copy()
    if path_param and isinstance(args.get(path_param), str):
        args[path_param] = str(root / args[path_param])
    payload = {"tool_name": tool_name, "arguments": args, "cwd": str(root)}
    data = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


_SCHEMA = """
CREATE TABLE IF NOT EXISTS execution_journal (
    operation_id TEXT NOT NULL,
    attempt INTEGER NOT NULL CHECK (attempt >= 1),
    run_id TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    cwd TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    owner_pid INTEGER NOT NULL,
    execution_status TEXT NOT NULL,
    outcome_status TEXT,
    PRIMARY KEY (operation_id, attempt)
);
CREATE INDEX IF NOT EXISTS unfinished_attempts
    ON execution_journal(execution_status)
    WHERE execution_status IN ('pending', 'running');
"""

# 首次登记固定为 1。后续尝试必须紧接同一请求的已确认失败记录。
_CLAIM = """
INSERT INTO execution_journal
    (operation_id, attempt, run_id, tool_name, cwd, request_hash, owner_pid, execution_status)
SELECT :operation_id, :attempt, :run_id, :tool_name, :cwd, :request_hash, :owner_pid, 'running'
WHERE :attempt = 1 OR EXISTS (
    SELECT 1 FROM execution_journal
    WHERE operation_id = :operation_id AND attempt = :attempt - 1
      AND request_hash = :request_hash AND outcome_status = 'failure'
)
ON CONFLICT(operation_id, attempt) DO NOTHING
"""


class ExecutionJournal:
    def __init__(self, db: aiosqlite.Connection):
        self._db = db

    @classmethod
    @asynccontextmanager
    async def open(cls, path: Path) -> AsyncIterator["ExecutionJournal"]:
        async with aiosqlite.connect(path, isolation_level=None) as db:
            db.row_factory = aiosqlite.Row
            # 多进程首次打开时，切换日志模式可能立即返回 SQLITE_BUSY。
            for delay in (0.01, 0.05, None):
                try:
                    async with db.execute("PRAGMA journal_mode=WAL") as cursor:
                        await cursor.fetchone()
                    break
                except aiosqlite.OperationalError as error:
                    if (
                        getattr(error, "sqlite_errorcode", None) != sqlite3.SQLITE_BUSY
                        or delay is None
                    ):
                        raise
                    await asyncio.sleep(delay)
            async with db.executescript(_SCHEMA):
                pass
            yield cls(db)

    async def get(self, operation_id: str, attempt: int) -> ExecutionRecord | None:
        async with self._db.execute(
            "SELECT * FROM execution_journal WHERE operation_id=? AND attempt=?",
            (operation_id, attempt),
        ) as cursor:
            row = await cursor.fetchone()
        return ExecutionRecord(**row) if row else None

    async def unfinished(self) -> list[ExecutionRecord]:
        async with self._db.execute(
            "SELECT * FROM execution_journal WHERE execution_status IN ('pending', 'running')"
        ) as cursor:
            return [ExecutionRecord(**row) async for row in cursor]

    async def claim(
        self,
        *,
        operation_id: str,
        run_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        cwd: Path,
        attempt: int = 1,
        path_param: str | None = None,
    ) -> Claim:
        """调用方负责决定是否允许重试。只有 acquired 为真才能启动工具。"""
        record = ExecutionRecord(
            operation_id=operation_id,
            run_id=run_id,
            attempt=attempt,
            tool_name=tool_name,
            cwd=str(cwd.absolute()),
            owner_pid=os.getpid(),
            request_hash=request_hash(tool_name, arguments, cwd, path_param=path_param),
            execution_status=ExecutionStatus.RUNNING,
        )
        async with self._db.execute(_CLAIM, record.model_dump()) as cursor:
            acquired = cursor.rowcount == 1
        if acquired:
            return Claim(True, record)

        existing = await self.get(operation_id, attempt)
        first = existing or await self.get(operation_id, 1)
        if first and first.request_hash != record.request_hash:
            raise RequestConflict(operation_id)
        if existing is None:
            raise InvalidTransition("缺少前一次尝试或尚未确认失败")
        return Claim(False, existing)

    async def finish(
        self, record: ExecutionRecord, status: ExecutionStatus, outcome: OutcomeStatus
    ) -> ExecutionRecord:
        if record.execution_status != ExecutionStatus.RUNNING:
            raise InvalidTransition("只能结束运行中的尝试")
        updated = ExecutionRecord(
            **{
                **record.model_dump(),
                "execution_status": status,
                "outcome_status": outcome,
            }
        )
        if updated.outcome_status is None:
            raise InvalidTransition("结束时必须提供结果")
        await self._update(record, updated)
        return updated

    async def reconcile(self, record: ExecutionRecord, outcome: OutcomeStatus) -> ExecutionRecord:
        updated = record.reconcile(outcome)
        await self._update(record, updated)
        return updated

    async def _update(self, old: ExecutionRecord, new: ExecutionRecord) -> None:
        async with self._db.execute(
            """UPDATE execution_journal SET execution_status=?, outcome_status=?
               WHERE operation_id=? AND attempt=? AND request_hash=? AND run_id=?
                 AND owner_pid=? AND execution_status=? AND outcome_status IS ?""",
            (
                new.execution_status,
                new.outcome_status,
                old.operation_id,
                old.attempt,
                old.request_hash,
                old.run_id,
                old.owner_pid,
                old.execution_status,
                old.outcome_status,
            ),
        ) as cursor:
            if cursor.rowcount != 1:
                raise InvalidTransition("记录不存在或已被其他执行者更新")
