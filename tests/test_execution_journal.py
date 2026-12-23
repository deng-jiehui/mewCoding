import asyncio
import sqlite3

import pytest

from mewcode.runtime.execution import ExecutionStatus as Status
from mewcode.runtime.execution import OutcomeStatus as Outcome
from mewcode.runtime.journal import (
    ExecutionJournal,
    InvalidTransition,
    RequestConflict,
    request_hash,
)


@pytest.fixture
def request_args(tmp_path):
    return {
        "operation_id": "op",
        "run_id": "run",
        "tool_name": "write_file",
        "cwd": tmp_path,
        "arguments": {"path": "./a", "content": "./a"},
        "path_param": "path",
    }


def test_fingerprint(tmp_path):
    def digest(args, cwd=tmp_path, tool="write_file", param="path"):
        return request_hash(tool, args, cwd, path_param=param)

    args = {"path": "./a", "content": "./a", "meta": {"x": 1, "y": 2}}
    expected = digest(args)
    assert expected == digest({"meta": {"y": 2, "x": 1}, "content": "./a", "path": "a"})
    assert args["path"] == "./a"
    assert expected != digest(dict(args, content="a"))
    assert expected != digest(args, tmp_path / "other")
    assert expected != digest(args, tool="edit_file")
    assert digest(args, param=None) != digest(dict(args, path="a"), param=None)
    with pytest.raises(ValueError):
        digest({"x": float("nan")})


async def test_restart_and_reconciliation(tmp_path, request_args):
    path = tmp_path / "journal.db"
    async with ExecutionJournal.open(path) as db:
        claim = await db.claim(**request_args)
        assert claim.acquired
    async with ExecutionJournal.open(path) as db:
        assert await db.unfinished() == [claim.record]
        assert not (await db.claim(**request_args)).acquired
        unknown = await db.finish(claim.record, Status.TIMED_OUT, Outcome.UNKNOWN)
        assert await db.unfinished() == []
        with pytest.raises(InvalidTransition):
            await db.claim(**request_args, attempt=2)
        resolved = await db.reconcile(unknown, Outcome.SUCCESS)
        with pytest.raises(InvalidTransition):
            await db.reconcile(unknown, Outcome.FAILURE)
        with pytest.raises(InvalidTransition):
            await db.finish(claim.record, Status.FAILED, Outcome.FAILURE)
        with pytest.raises(InvalidTransition):
            await db.claim(**request_args, attempt=2)
    async with ExecutionJournal.open(path) as db:
        assert await db.get("op", 1) == resolved
        assert resolved.execution_status == Status.TIMED_OUT
    with sqlite3.connect(path) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone() == ("wal",)
    conn.close()


async def test_concurrent_claim_and_retry(tmp_path, request_args):
    path = tmp_path / "journal.db"
    async with ExecutionJournal.open(path) as a, ExecutionJournal.open(path) as b:
        for attempt in (1, 2):
            args = dict(request_args, attempt=attempt, run_id=f"run-{attempt}")
            claims = await asyncio.gather(*(db.claim(**args) for db in (a, b, a, b)))
            assert sum(c.acquired for c in claims) == 1
            assert all(c.record == claims[0].record for c in claims)
            await a.finish(claims[0].record, Status.FAILED, Outcome.FAILURE)
        first, second = await a.get("op", 1), await b.get("op", 2)
        assert first.run_id != second.run_id
        assert first.request_hash == second.request_hash


async def test_conflict_and_attempt_gaps(tmp_path, request_args):
    async with ExecutionJournal.open(tmp_path / "journal.db") as db:
        with pytest.raises(InvalidTransition):
            await db.claim(**request_args, attempt=2)
        claim = await db.claim(**request_args)
        with pytest.raises(InvalidTransition):
            await db.claim(**request_args, attempt=2)
        await db.finish(claim.record, Status.FAILED, Outcome.FAILURE)
        changed = dict(request_args, arguments={"path": "a", "content": "different"})
        for attempt in (1, 2):
            with pytest.raises(RequestConflict):
                await db.claim(**changed, attempt=attempt)
        with pytest.raises(InvalidTransition):
            await db.claim(**request_args, attempt=3)
        assert await db.get("op", 2) is None


def _claim_in_process(path, args, barrier, results):
    async def run():
        async with ExecutionJournal.open(path) as db:
            barrier.wait(timeout=15)
            claim = await db.claim(**args)
            results.put((claim.acquired, claim.record.owner_pid))

    asyncio.run(run())


def test_independent_processes(tmp_path, request_args):
    import multiprocessing

    ctx = multiprocessing.get_context("spawn")
    path = tmp_path / "shared.db"
    barrier, results = ctx.Barrier(2), ctx.Queue()
    workers = [
        ctx.Process(target=_claim_in_process, args=(path, request_args, barrier, results))
        for _ in range(2)
    ]
    for worker in workers:
        worker.start()
    try:
        for worker in workers:
            worker.join(timeout=25)
            assert worker.exitcode == 0
        claims = [results.get(timeout=2) for _ in workers]
        assert sum(acquired for acquired, _ in claims) == 1
        assert claims[0][1] == claims[1][1] in {worker.pid for worker in workers}
    finally:
        for worker in workers:
            if worker.is_alive():
                worker.kill()
                worker.join()
        results.close()
