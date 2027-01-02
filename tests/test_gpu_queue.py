import signal
import sqlite3
import subprocess
import sys

import pytest

if sys.platform != "linux":
    pytest.skip("Linux GPU worker", allow_module_level=True)

from scripts import gpu_queue as queue


def card(free=24000):
    return queue.Card("GPU-test", 24564, free, 95)


@pytest.fixture
def q(tmp_path, monkeypatch):
    monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)
    monkeypatch.setattr(queue.Queue, "start", lambda self: None)
    monkeypatch.setattr(queue, "POLL", 0)
    monkeypatch.setattr(queue, "gpu", card)
    return queue.Queue(tmp_path / "jobs")


def read(q, job):
    with q.db() as db:
        return dict(db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone())


@pytest.mark.parametrize("sample,available", [
    ("GPU-x, 24564, 24000, 0", True),
    ("GPU-x, 24564, 12288, 100", True),
    ("GPU-x, 24564, 12287, 0", False),
    ("GPU-x, 24564, 24000, N/A", False),
    ("GPU-x, 24564, 25000, 0", False),
    ("", False),
])
def test_load_check(sample, available, monkeypatch):
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "GPU-x")
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: sample)
    assert queue.ready_for_load("inference") is available


def test_missing_driver(monkeypatch):
    def missing(*a, **kw):
        raise FileNotFoundError
    monkeypatch.setattr(subprocess, "check_output", missing)
    assert queue.gpu() is None


def test_no_launch_when_card_claimed_during_check(q, monkeypatch):
    job = q.submit(["unused"])
    samples = iter([card(), None])
    monkeypatch.setattr(queue, "gpu", lambda: next(samples))
    q.tick()
    assert read(q, job)["attempts"] == 0


def test_fifo_persistence_pause_and_cancel(q):
    first = q.submit(["unused"])
    second = q.submit(["unused"])
    q.pause(True)
    other = queue.Queue(q.root)
    assert other.pending() is None
    other.pause(False)
    assert q.pending()["id"] == first
    q.cancel(first)
    assert other.pending()["id"] == second
    other.pending(claim=True)
    q.cancel(second)
    other.finish(second, -signal.SIGKILL)
    assert read(q, second)["state"] == "cancelled"
    assert q.pending() is None


def test_retry_waits_for_idle_and_preserves_attempts(q, monkeypatch):
    job = q.submit([sys.executable, "-c", """
import os, signal, sys
from pathlib import Path
assert os.environ["CUDA_VISIBLE_DEVICES"] == "GPU-test"
assert sys.argv[1] == os.environ["MEW_ATTEMPT_DIR"]
assert "DUMMY_SECRET" not in os.environ
Path(sys.argv[1]).mkdir()
print(os.environ["MEW_ATTEMPT"])
if os.environ["MEW_ATTEMPT"] == "1":
    os.kill(os.getpid(), signal.SIGTERM)
""", "{attempt_dir}"])
    monkeypatch.setenv("DUMMY_SECRET", "hidden")
    q.tick()
    row = read(q, job)
    assert row["state"] == "retry" and q.pending() is None
    monkeypatch.setattr(queue.time, "time", lambda: row["ready"] + 1)
    with monkeypatch.context() as m:
        m.setattr(queue, "gpu", lambda: None)
        q.tick()
    assert read(q, job)["attempts"] == 1
    queue.Queue(q.root).tick()
    assert read(q, job)["state"] == "done"
    for n in (1, 2):
        assert (q.root / str(job) / f"attempt-{n}.log").read_text().strip() == str(n)


def test_interrupted_worker_requires_exclusive_lock(q):
    job = q.submit(["unused"])
    q.pending(claim=True)
    with queue.exclusive(q.root.parent / "4090d.lock"):
        q.tick()
        assert read(q, job)["state"] == "running"
    q.tick()
    assert read(q, job)["state"] == "retry"


@pytest.mark.parametrize("code", [1, 127, -signal.SIGSEGV, 137])
def test_errors_or_exhausted_retries_are_terminal(q, code):
    job = q.submit(["unused"], retries=0 if code == 137 else 3)
    q.pending(claim=True)
    q.finish(job, code)
    assert read(q, job)["state"] == "failed"


def test_submission_validation(q, monkeypatch):
    with pytest.raises(ValueError):
        q.submit("echo oops")
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "")
    with pytest.raises(ValueError):
        q.submit(["unused"])


def test_pause_during_confirmation_prevents_start(q, monkeypatch):
    job = q.submit(["unused"])
    monkeypatch.setattr(queue.time, "sleep", lambda _: q.pause(True))
    q.tick()
    assert read(q, job)["state"] == "queued"


def test_shared_lock_and_retry_limit(q, monkeypatch):
    job = q.submit(["unused"], retries=1)
    with queue.exclusive(q.root.parent / "4090d.lock"):
        q.tick()
        assert read(q, job)["attempts"] == 0
    q.pending(claim=True)
    q.finish(job, -9)
    when = read(q, job)["ready"]
    monkeypatch.setattr(queue.time, "time", lambda: when + 1)
    q.pending(claim=True)
    q.finish(job, 137)
    assert read(q, job)["state"] == "failed"
    assert q.pending() is None


@pytest.mark.parametrize("free,expected", [
    (12287, None), (12288, "inference"), (20479, "inference"), (20480, "training")
])
def test_oldest_fitting_job(q, monkeypatch, free, expected):
    train = q.submit(["unused"])
    infer = q.submit(["unused"], kind="inference")
    monkeypatch.setattr(queue, "gpu", lambda: card(free))
    monkeypatch.setattr(q, "execute", lambda *a: 0)
    q.tick()
    assert read(q, train)["attempts"] == int(expected == "training")
    assert read(q, infer)["attempts"] == int(expected == "inference")


def test_require_both_samples(q, monkeypatch):
    job = q.submit(["unused"])
    q.submit(["unused"], kind="inference")
    samples = iter([card(15000), card(23000)])
    monkeypatch.setattr(queue, "gpu", lambda: next(samples))
    monkeypatch.setattr(q, "execute", lambda *a: 0)
    q.tick()
    assert read(q, job)["attempts"] == 0


def test_pressure_only_stops_child_and_requeues(q, monkeypatch):
    job = q.submit([sys.executable, "-c", "import time; time.sleep(15)"], kind="inference")
    samples = iter([card(12288), card(12288), card(1000)])
    monkeypatch.setattr(queue, "gpu", lambda: next(samples))
    q.tick()
    assert read(q, job)["state"] == "retry"
    assert read(q, job)["result"] == "resource backoff"


@pytest.mark.parametrize("kind,cap", [("training", 18), ("inference", 10)])
def test_allocator_limit_in_child(q, kind, cap):
    job = q.submit([sys.executable, "-c", """
import os,sys
fraction = float(os.environ["PYTORCH_ALLOC_CONF"].split("per_process_memory_fraction:")[1])
assert abs(fraction * 24564 - int(sys.argv[1])*1024) < 1e-5
""", str(cap)], kind=kind)
    q.tick()
    assert read(q, job)["state"] == "done"


def test_stricter_allocator_setting_kept():
    env = {"PYTORCH_CUDA_ALLOC_CONF": "max_split_size_mb:512,per_process_memory_fraction:0.3"}
    assert queue.allocator_config(env, "inference", 24564) == env["PYTORCH_CUDA_ALLOC_CONF"]
    with pytest.raises(ValueError):
        queue.allocator_config({"PYTORCH_ALLOC_CONF": "backend:cudaMallocAsync"}, "training", 24564)


def test_preserve_existing_queue_on_migration(tmp_path):
    with sqlite3.connect(tmp_path / "queue.sqlite") as db:
        db.executescript("""
        CREATE TABLE jobs (id INTEGER PRIMARY KEY, state TEXT, attempts INTEGER);
        INSERT INTO jobs VALUES (1,'retry',2);
        CREATE TABLE control (id INTEGER PRIMARY KEY, paused INTEGER);
        INSERT INTO control VALUES (1,1);
        """)
    q = queue.Queue(tmp_path)
    other = queue.Queue(tmp_path)
    assert read(q, 1) == dict(id=1, state="retry", attempts=2, kind="training")
    with other.db() as db:
        assert db.execute("SELECT paused FROM control").fetchone()[0] == 1


def reserves(n=6, kind="inference"):
    return [dict(name=f"backup-{kind}-{i}", argv=["unused", str(i)], kind=kind) for i in range(n)]


def test_reserve_refills_on_claim_even_when_task_is_long(q):
    ids = q.reserve(reserves())
    assert [read(q, j)["state"] for j in ids] == ["queued"]*3 + ["standby"]*3
    first = q.pending(claim=True)
    q.finish(first["id"], 0)
    assert read(q, ids[3])["state"] == "standby"
    second = q.pending(claim=True)
    assert second["id"] == ids[1]
    assert [read(q, j)["state"] for j in ids[2:]] == ["queued"]*3 + ["standby"]
    q.finish(second["id"], 0)
    assert queue.Queue(q.root).reserve(reserves()) == ids
    assert read(q, ids[0])["state"] == "done"


def test_different_thresholds_do_not_starve_inference(q, monkeypatch):
    train = q.reserve(reserves(5, "training"))
    infer = q.reserve(reserves())
    assert q.pending(free=12288)["id"] == infer[0]
    assert q.pending(free=20480)["id"] == train[0]
    manual = q.submit(["train"])
    assert q.pending(free=20480)["id"] == manual
    assert q.pending(free=12288)["id"] == infer[0]
    monkeypatch.setattr(queue, "gpu", lambda: card(12287))
    q.tick()
    assert all(read(q, j)["attempts"] == 0 for j in train + infer)


def test_paused_standby_cancel_never_recreated(q):
    q.pause(True)
    ids = q.reserve(reserves())
    q.cancel(ids[1])
    q.tick()
    assert read(q, ids[0])["state"] == "standby"
    q.pause(False)
    q.refill()
    assert q.reserve(reserves()) == ids
    assert read(q, ids[1])["state"] == "cancelled"
    assert read(q, ids[3])["state"] == "queued"


def test_delayed_retries_allow_refill_and_do_not_loop_on_failure(q, monkeypatch):
    ids = q.reserve(reserves())
    for _ in range(2):
        job = q.pending(claim=True)["id"]
        q.finish(job, queue.TEMPFAIL)
    q.refill()
    assert read(q, ids[4])["state"] == "queued"
    monkeypatch.setattr(q, "execute", lambda *args: 1)
    for _ in range(6):
        q.tick()
    assert q.pending() is None
    assert q.reserve(reserves()) == ids
    assert [read(q, i)["state"] for i in ids] == ["retry"]*2 + ["failed"]*4


def test_reserve_conflict_rolls_back_batch(q):
    q.reserve(reserves(1))
    with pytest.raises(ValueError, match="Conflicting"):
        q.reserve([reserves(2)[1], dict(reserves(1)[0], argv=["different"])])
    with q.db() as db:
        assert db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1
    with pytest.raises(ValueError):
        q.reserve([dict(argv=["unnamed"])])


def test_concurrent_refill_is_atomic(q):
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=4) as pool:
        batches = list(pool.map(lambda _: q.reserve(reserves()), range(8)))
    assert batches == [batches[0]]*8
    with q.db() as db:
        assert db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 6
        assert db.execute("SELECT COUNT(*) FROM jobs WHERE state='queued'").fetchone()[0] == 3
