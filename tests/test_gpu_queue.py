import signal
import subprocess
import sys

import pytest

if sys.platform != "linux":
    pytest.skip("Linux GPU worker", allow_module_level=True)

from scripts import gpu_queue as queue


@pytest.fixture
def q(tmp_path, monkeypatch):
    monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)
    monkeypatch.setattr(queue.Queue, "start", lambda self: None)
    monkeypatch.setattr(queue, "POLL", 0)
    monkeypatch.setattr(queue, "gpu", lambda: ("GPU-test", "idle"))
    return queue.Queue(tmp_path / "jobs")


def read(q, job):
    with q.db() as db:
        return dict(db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone())


@pytest.mark.parametrize("sample,processes,idle", [
    ("GPU-x, 24564, 24000, 84, 0", "", True),
    ("GPU-x, 24564, 4513, 19571, 0", "", False),
    ("GPU-x, 24564, 24000, 84, 90", "", False),
    ("GPU-x, 24564, 24000, 84, 0", "234", False),
    ("GPU-x, 24564, 24000, 84, N/A", "", False),
    ("GPU-x, 24564, 100, 0, 0", "", False),
    ("", "", False),
])
def test_idle_checks(sample, processes, idle, monkeypatch):
    values = iter((sample, processes))
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: next(values))
    assert bool(queue.gpu()[0]) is idle


def test_missing_driver(monkeypatch):
    def missing(*a, **kw):
        raise FileNotFoundError
    monkeypatch.setattr(subprocess, "check_output", missing)
    assert queue.gpu()[0] is None


def test_no_launch_when_card_claimed_during_check(q, monkeypatch):
    job = q.submit(["unused"])
    samples = iter(["GPU-x", None])
    monkeypatch.setattr(queue, "gpu", lambda: (next(samples), ""))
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
        m.setattr(queue, "gpu", lambda: (None, "busy"))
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
