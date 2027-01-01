"""Single-card Linux queue for trusted local training and inference commands."""

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import time

SCRIPT = Path(__file__).resolve()
ROOT = SCRIPT.parents[1] / ".mewcode/training/gpu-queue"
POLL = 5
ENV_KEYS = ("PATH", "PYTHONPATH", "LD_LIBRARY_PATH", "VIRTUAL_ENV", "HF_HOME",
            "HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "OMP_NUM_THREADS",
            "TOKENIZERS_PARALLELISM", "PYTORCH_CUDA_ALLOC_CONF")
INTERRUPTED = {-1, -2, -9, -15, 129, 130, 137, 143}


def gpu():
    """A container may see no process IDs even when another tenant owns the card."""
    def smi(query):
        return subprocess.check_output(
            ["nvidia-smi", "-i", "0", query, "--format=csv,noheader,nounits"],
            text=True, timeout=5, stderr=subprocess.DEVNULL,
        ).strip()

    try:
        uuid, total, free, used, util = map(str.strip, smi(
            "--query-gpu=uuid,memory.total,memory.free,memory.used,utilization.gpu"
        ).split(","))
        total, free, used, util = map(int, (total, free, used, util))
        jobs = smi("--query-compute-apps=pid")
        idle = (uuid.startswith("GPU-") and total >= 22000 and 0 <= used <= 256
                and 0 <= total - free <= 1024 and 0 <= util <= 3 and not jobs)
        return (uuid if idle else None), f"{free}/{total} MiB free, {util}% GPU, visible jobs={len(jobs.splitlines())}"
    except (ValueError, OSError, subprocess.SubprocessError):
        return None, "GPU probe unavailable"


@contextmanager
def exclusive(path, *, wait=False):
    with path.open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            yield None
        else:
            yield handle.fileno()


class Queue:
    def __init__(self, root=ROOT):
        self.root = Path(root).resolve()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.session = "mew-gpu-" + hashlib.sha256(os.fsencode(self.root)).hexdigest()[:10]
        with self.db() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS jobs (
              id INTEGER PRIMARY KEY, name TEXT, command TEXT, cwd TEXT, env TEXT,
              retries INTEGER, attempts INTEGER DEFAULT 0, state TEXT DEFAULT 'queued',
              ready REAL DEFAULT 0, result TEXT DEFAULT '', cancel INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS control (id INTEGER PRIMARY KEY, paused INTEGER);
            INSERT OR IGNORE INTO control VALUES (1, 0);
            """)

    @contextmanager
    def db(self):
        conn = sqlite3.connect(self.root / "queue.sqlite", timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def start(self):
        # tmux owns the supervisor session. No cron jobs or container startup changes.
        cmd = ["tmux", "new-session", "-d", "-s", self.session,
               sys.executable, "-I", str(SCRIPT), "--directory", str(self.root), "serve"]
        if subprocess.run(cmd, stderr=subprocess.DEVNULL).returncode:
            subprocess.run(["tmux", "has-session", "-t", "=" + self.session], check=True)

    def submit(self, argv, *, name=None, cwd=None, retries=5):
        if not isinstance(argv, (list, tuple)) or not argv or type(retries) is not int or retries < 0:
            raise ValueError("Supply an argv list and a nonnegative retry limit")
        args = [os.fsdecode(x) for x in argv]
        if not args[0] or any("\0" in x for x in args):
            raise ValueError("Invalid command")
        if os.getenv("CUDA_VISIBLE_DEVICES", "0") != "0":
            raise ValueError("Queue is dedicated to GPU 0. Check CUDA_VISIBLE_DEVICES")
        env = {key: os.environ[key] for key in ENV_KEYS if key in os.environ}
        with self.db() as db:
            job = db.execute(
                "INSERT INTO jobs(name,command,cwd,env,retries) VALUES(?,?,?,?,?)",
                (name or Path(args[0]).name, json.dumps(args),
                 str(Path(cwd or ".").resolve()), json.dumps(env), retries),
            ).lastrowid
        try:
            self.start()
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError(f"Job {job} saved. Check tmux and run start, do not resubmit") from exc
        return job

    def pause(self, value):
        with self.db() as db:
            db.execute("UPDATE control SET paused=?", (int(value),))

    def cancel(self, job):
        with self.db() as db:
            if not db.execute("""
                UPDATE jobs SET cancel=1, state=CASE WHEN state='running' THEN state ELSE 'cancelled' END
                WHERE id=? AND state IN ('running','queued','retry')""", (job,)).rowcount:
                raise ValueError("Unknown or finished job")

    def pending(self, claim=False):
        with self.db() as db:
            if claim:
                db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT * FROM jobs WHERE state IN ('queued','retry') AND ready<=?
                AND NOT (SELECT paused FROM control) ORDER BY id LIMIT 1""", (time.time(),)).fetchone()
            if row and claim:
                db.execute("UPDATE jobs SET state='running',attempts=attempts+1 WHERE id=?", (row["id"],))
                return db.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone()
            return row

    def finish(self, job, code):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM jobs WHERE id=? AND state='running'", (job,)).fetchone()
            if not row:
                return
            ready = 0
            if row["cancel"]:
                state = "cancelled"
            elif code == 0:
                state = "done"
            elif (code in INTERRUPTED or code is None) and row["attempts"] <= row["retries"]:
                state = "retry"
                ready = time.time() + min(300, 30 * 2 ** min(4, row["attempts"] - 1))
            else:
                state = "failed"
            reason = "worker lost" if code is None else f"exit {code}"
            db.execute("UPDATE jobs SET state=?,ready=?,result=? WHERE id=?", (state, ready, reason, job))

    def execute(self, row, uuid, lock):
        job, attempt = row["id"], row["attempts"]
        folder = self.root / str(job)
        folder.mkdir(mode=0o700, exist_ok=True)
        output = folder / f"attempt-{attempt}"
        argv = [str(output) if x == "{attempt_dir}" else x for x in json.loads(row["command"])]
        env = {key: os.environ[key] for key in ("HOME", "USER", "LANG") if key in os.environ}
        env.update(json.loads(row["env"]), CUDA_VISIBLE_DEVICES=uuid, MEW_JOB_DIR=str(folder),
                   MEW_ATTEMPT=str(attempt), MEW_ATTEMPT_DIR=str(output), PYTHONUNBUFFERED="1")
        with output.with_suffix(".log").open("ab", buffering=0) as log:
            try:
                process = subprocess.Popen(argv, cwd=row["cwd"], env=env, stdin=subprocess.DEVNULL,
                                           stdout=log, stderr=log, start_new_session=True,
                                           pass_fds=(lock,))
            except OSError as exc:
                log.write(f"{exc}\n".encode())
                return 127
            while process.poll() is None:
                with self.db() as db:
                    cancel = db.execute("SELECT cancel FROM jobs WHERE id=?", (job,)).fetchone()[0]
                if cancel:
                    # Only signal the child session owned by this worker, never a saved PID.
                    try:
                        os.killpg(process.pid, signal.SIGTERM)
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    return process.wait()
                try:
                    return process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    pass
            return process.returncode

    def tick(self):
        with self.db() as db:
            lost = db.execute("SELECT id FROM jobs WHERE state='running'").fetchall()
        if not lost and not self.pending():
            return
        card = self.root.parent / "4090d.lock"
        if lost:
            # A surviving child inherits the lock even if the worker dies.
            with exclusive(card) as lock:
                if lock is not None:
                    for row in lost:
                        self.finish(row["id"], None)
            return
        uuid, _ = gpu()
        if not uuid:
            return
        time.sleep(POLL)
        with exclusive(card) as lock:
            if lock is None or gpu()[0] != uuid:
                return
            row = self.pending(claim=True)
            if row:
                code = self.execute(row, uuid, lock)
                self.finish(row["id"], code)

    def serve(self):
        with exclusive(self.root / "supervisor.lock") as owner:
            if owner is None:
                return
            with (self.root / "worker.log").open("ab") as log:
                while True:
                    rc = subprocess.call([sys.executable, "-I", str(SCRIPT), "--directory",
                                          str(self.root), "work"], stdout=log, stderr=log)
                    log.write(f"{time.ctime()} worker exit {rc}\n".encode())
                    log.flush()
                    if rc == 0:
                        return
                    time.sleep(10)

    def work(self):
        with exclusive(self.root / "worker.lock", wait=True):
            while True:
                self.tick()
                time.sleep(POLL)

    def status(self):
        with exclusive(self.root / "worker.lock") as lock, self.db() as db:
            paused = db.execute("SELECT paused FROM control").fetchone()[0]
            print("worker", "online" if lock is None else "offline", "paused" if paused else "enabled")
            for row in db.execute("SELECT * FROM jobs ORDER BY id"):
                wait = max(0, int(row["ready"] - time.time()))
                print(row["id"], row["name"], row["state"], f"attempts={row['attempts']}",
                      row["result"], f"backoff={wait}s" if wait else "")
        print(gpu()[1])
        print(self.root)


def enqueue(argv, *, name=None, cwd=None, retries=5):
    """Queue one foreground command and ensure the background worker is running."""
    return Queue().submit(argv, name=name, cwd=cwd, retries=retries)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=ROOT, help=argparse.SUPPRESS)
    commands = parser.add_subparsers(dest="action", required=True)
    add = commands.add_parser("submit")
    add.add_argument("--name")
    add.add_argument("--retries", type=int, default=5)
    add.add_argument("argv", nargs=argparse.REMAINDER)
    commands.add_parser("cancel").add_argument("id", type=int)
    for command in ("status", "pause", "resume", "start", "serve", "work"):
        commands.add_parser(command)
    args = parser.parse_args()
    q = Queue(args.directory)
    if args.action == "submit":
        argv = args.argv[1:] if args.argv[:1] == ["--"] else args.argv
        print(q.submit(argv, name=args.name, retries=args.retries))
    elif args.action == "cancel":
        q.cancel(args.id)
    elif args.action in ("pause", "resume"):
        q.pause(args.action == "pause")
        if args.action == "resume":
            q.start()
    else:
        getattr(q, args.action)()


if __name__ == "__main__":
    main()
