"""Single-card Linux queue for trusted local training and inference commands."""

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import hashlib
import json
import os
import math
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import time

SCRIPT = Path(__file__).resolve()
ROOT = SCRIPT.parents[1] / ".mewcode/training/gpu-queue"
POLL = 5
LOW_QUEUE = 1
TARGET_QUEUE = 3
REQUIRED = {"inference": 12 * 1024, "training": 20 * 1024}  # MiB
HEADROOM = 2048
LOW_WATER = 1024
TEMPFAIL = 75
ENV_KEYS = ("PATH", "PYTHONPATH", "LD_LIBRARY_PATH", "VIRTUAL_ENV", "HF_HOME",
            "HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "OMP_NUM_THREADS",
            "TOKENIZERS_PARALLELISM", "PYTORCH_CUDA_ALLOC_CONF", "PYTORCH_ALLOC_CONF")
INTERRUPTED = {-1, -2, -9, -15, 129, 130, 137, 143}


@dataclass(frozen=True)
class Card:
    uuid: str
    total: int
    free: int
    util: int


def gpu():
    """Use board-level memory. Other tenants' PIDs may be invisible in Docker."""
    try:
        raw = subprocess.check_output(
            ["nvidia-smi", "-i", "0", "--query-gpu=uuid,memory.total,memory.free,utilization.gpu",
             "--format=csv,noheader,nounits"], text=True, timeout=3, stderr=subprocess.DEVNULL,
        )
        uuid, total, free, util = map(str.strip, raw.split(","))
        card = Card(uuid, int(total), int(free), int(util))
        if (uuid.startswith("GPU-") and 0 < card.total and 0 <= card.free <= card.total
                and 0 <= card.util <= 100):
            return card
    except (ValueError, OSError, subprocess.SubprocessError):
        pass
    return None


def ready_for_load(kind):
    """Recheck after CPU preparation, before creating a CUDA context."""
    card = gpu()
    return bool(card and card.uuid == os.environ.get("CUDA_VISIBLE_DEVICES", card.uuid)
                and card.free >= REQUIRED[kind])


def allocator_config(env, kind, total):
    # Both spellings are accepted by the pinned PyTorch. Preserve stricter limits.
    config = env.get("PYTORCH_ALLOC_CONF", env.get("PYTORCH_CUDA_ALLOC_CONF", ""))
    fraction = (REQUIRED[kind] - HEADROOM) / total
    options = []
    for part in config.split(","):
        key, _, value = part.partition(":")
        if key.strip() == "per_process_memory_fraction":
            limit = float(value)
            if not math.isfinite(limit) or not 0 < limit <= 1:
                raise ValueError("Invalid PyTorch fraction")
            fraction = min(fraction, limit)
        elif key.strip() == "backend" and value.strip() != "native":
            raise ValueError("Shared jobs require the native PyTorch allocator")
        elif part.strip():
            options.append(part)
    options.append(f"per_process_memory_fraction:{fraction}")
    return ",".join(options)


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
            CREATE TABLE IF NOT EXISTS reserves (
              name TEXT PRIMARY KEY, job INTEGER UNIQUE NOT NULL REFERENCES jobs(id));
            CREATE TABLE IF NOT EXISTS control (id INTEGER PRIMARY KEY, paused INTEGER);
            INSERT OR IGNORE INTO control VALUES (1, 0);
            """)
            db.execute("BEGIN IMMEDIATE")
            if "kind" not in {r["name"] for r in db.execute("PRAGMA table_info(jobs)")}:
                db.execute("ALTER TABLE jobs ADD COLUMN kind TEXT NOT NULL DEFAULT 'training' "
                           "CHECK(kind IN ('training','inference'))")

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

    @staticmethod
    def _spec(argv, *, kind="training", name=None, cwd=None, retries=5):
        if not isinstance(argv, (list, tuple)) or not argv or type(retries) is not int or retries < 0:
            raise ValueError("Supply an argv list and a nonnegative retry limit")
        if kind not in REQUIRED:
            raise ValueError("Unknown GPU job kind")
        args = [os.fsdecode(x) for x in argv]
        if not args[0] or any("\0" in x for x in args):
            raise ValueError("Invalid command")
        if os.getenv("CUDA_VISIBLE_DEVICES", "0") != "0":
            raise ValueError("Queue is dedicated to GPU 0. Check CUDA_VISIBLE_DEVICES")
        env = {key: os.environ[key] for key in ENV_KEYS if key in os.environ}
        allocator_config(env, kind, REQUIRED[kind])  # Validate before committing the command.
        return (name or Path(args[0]).name, json.dumps(args), str(Path(cwd or ".").resolve()),
                json.dumps(env), retries, kind)

    def submit(self, argv, **options):
        spec = self._spec(argv, **options)
        with self.db() as db:
            job = db.execute(
                "INSERT INTO jobs(name,command,cwd,env,retries,kind) VALUES(?,?,?,?,?,?)",
                spec,
            ).lastrowid
        try:
            self.start()
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError(f"Job {job} saved. Check tmux and run start, do not resubmit") from exc
        return job

    def reserve(self, jobs):
        """Persist a batch of trusted commands once, even across restarts or cancellation."""
        specs = []
        for options in jobs:
            if not isinstance(options.get("name"), str) or not options["name"].strip():
                raise ValueError("Reserve jobs require a stable unique name")
            specs.append(self._spec(**options))
        if not specs:
            raise ValueError("Empty reserve")
        ids = []
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            for spec in specs:
                name = spec[0]
                row = db.execute("""
                    SELECT j.*, r.job FROM jobs j LEFT JOIN reserves r ON j.id=r.job
                    WHERE j.name=? ORDER BY j.id LIMIT 1""", (name,)).fetchone()
                if row:
                    if row["job"] is None or tuple(row[k] for k in
                            ("name", "command", "cwd", "env", "retries", "kind")) != spec:
                        raise ValueError(f"Conflicting job: {name}")
                    job = row["id"]
                else:
                    job = db.execute("""
                        INSERT INTO jobs(name,command,cwd,env,retries,kind,state)
                        VALUES(?,?,?,?,?,?,'standby')""", spec).lastrowid
                    db.execute("INSERT INTO reserves VALUES(?,?)", (name, job))
                ids.append(job)
            self._refill(db)
        self.start()
        return ids

    @staticmethod
    def _refill(db):
        """Caller holds BEGIN IMMEDIATE. Count ready work, excluding running and delayed retries."""
        if db.execute("SELECT paused FROM control").fetchone()[0]:
            return
        for kind in REQUIRED:
            ready = db.execute("""
                SELECT COUNT(*) FROM jobs WHERE kind=? AND state IN ('queued','retry')
                AND ready<=? AND cancel=0""", (kind, time.time())).fetchone()[0]
            if ready <= LOW_QUEUE:
                db.execute("""
                    UPDATE jobs SET state='queued' WHERE id IN (
                        SELECT id FROM jobs WHERE kind=? AND state='standby' AND cancel=0
                        ORDER BY id LIMIT ?)""", (kind, TARGET_QUEUE - ready))

    def refill(self):
        with self.db() as db:
            if db.execute("SELECT 1 FROM jobs WHERE state='standby' LIMIT 1").fetchone():
                db.execute("BEGIN IMMEDIATE")
                self._refill(db)

    def pause(self, value):
        with self.db() as db:
            db.execute("UPDATE control SET paused=?", (int(value),))

    def cancel(self, job):
        with self.db() as db:
            if not db.execute("""
                UPDATE jobs SET cancel=1, state=CASE WHEN state='running' THEN state ELSE 'cancelled' END
                WHERE id=? AND state IN ('running','queued','retry','standby')""", (job,)).rowcount:
                raise ValueError("Unknown or finished job")

    def pending(self, claim=False, free=None):
        with self.db() as db:
            if claim:
                db.execute("BEGIN IMMEDIATE")
            rows = db.execute("""
                SELECT * FROM jobs WHERE state IN ('queued','retry') AND ready<=?
                AND NOT (SELECT paused FROM control) AND cancel=0
                ORDER BY id IN (SELECT job FROM reserves), id""", (time.time(),))
            row = next((r for r in rows if free is None or REQUIRED[r["kind"]] <= free), None)
            if row and claim:
                db.execute("UPDATE jobs SET state='running',attempts=attempts+1 WHERE id=?", (row["id"],))
                self._refill(db)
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
            elif (code in INTERRUPTED or code in (None, TEMPFAIL)) and row["attempts"] <= row["retries"]:
                state = "retry"
                ready = time.time() + min(300, 30 * 2 ** min(4, row["attempts"] - 1))
            else:
                state = "failed"
            reason = {None: "worker lost", TEMPFAIL: "resource backoff"}.get(code, f"exit {code}")
            db.execute("UPDATE jobs SET state=?,ready=?,result=? WHERE id=?", (state, ready, reason, job))

    def execute(self, row, card, lock):
        job, attempt = row["id"], row["attempts"]
        folder = self.root / str(job)
        folder.mkdir(mode=0o700, exist_ok=True)
        output = folder / f"attempt-{attempt}"
        argv = [str(output) if x == "{attempt_dir}" else x for x in json.loads(row["command"])]
        env = {key: os.environ[key] for key in ("HOME", "USER", "LANG") if key in os.environ}
        env.update(json.loads(row["env"]), CUDA_VISIBLE_DEVICES=card.uuid, MEW_JOB_DIR=str(folder),
                   MEW_ATTEMPT=str(attempt), MEW_ATTEMPT_DIR=str(output), PYTHONUNBUFFERED="1")
        with output.with_suffix(".log").open("ab", buffering=0) as log:
            try:
                config = allocator_config(env, row["kind"], card.total)
                env.pop("PYTORCH_CUDA_ALLOC_CONF", None)
                env["PYTORCH_ALLOC_CONF"] = config
                process = subprocess.Popen(argv, cwd=row["cwd"], env=env, stdin=subprocess.DEVNULL,
                                           stdout=log, stderr=log, start_new_session=True,
                                           pass_fds=(lock,))
            except (OSError, ValueError) as exc:
                log.write(f"{exc}\n".encode())
                return 127
            while process.poll() is None:
                with self.db() as db:
                    cancel = db.execute("SELECT cancel FROM jobs WHERE id=?", (job,)).fetchone()[0]
                current = None if cancel else gpu()
                if (not current or current.uuid != card.uuid or current.free < LOW_WATER):
                    if process.poll() is not None:
                        return process.returncode
                    if not cancel:
                        log.write(b"GPU pressure or probe lost, yielding this job.\n")
                    # Only signal the child session owned by this worker, never a saved PID.
                    try:
                        os.killpg(process.pid, signal.SIGTERM)
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    code = process.wait()
                    return code if cancel else TEMPFAIL
                try:
                    return process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    pass
            return process.returncode

    def tick(self):
        self.refill()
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
        first = gpu()
        if not first or not self.pending(free=first.free):
            return
        time.sleep(POLL)
        with exclusive(card) as lock:
            if lock is None:
                return
            second = gpu()
            if not second or (first.uuid, first.total) != (second.uuid, second.total):
                return
            row = self.pending(claim=True, free=min(first.free, second.free))
            if row:
                code = self.execute(row, second, lock)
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
            for kind in REQUIRED:
                count = db.execute("SELECT COUNT(*) FROM jobs WHERE kind=? AND state='standby'",
                                   (kind,)).fetchone()[0]
                print(kind, f"standby={count}", f"refill={LOW_QUEUE}->{TARGET_QUEUE}")
            for row in db.execute("SELECT * FROM jobs ORDER BY id"):
                wait = max(0, int(row["ready"] - time.time()))
                print(row["id"], row["name"], row["state"], row["kind"],
                      f"need={REQUIRED[row['kind']]}MiB", f"attempts={row['attempts']}",
                      row["result"], f"backoff={wait}s" if wait else "")
        card = gpu()
        print(f"{card.free}/{card.total} MiB free, {card.util}% GPU" if card else "GPU probe unavailable")
        print(self.root)


def enqueue(argv, *, kind="training", name=None, cwd=None, retries=5):
    """Queue one foreground command and ensure the background worker is running."""
    return Queue().submit(argv, kind=kind, name=name, cwd=cwd, retries=retries)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=ROOT, help=argparse.SUPPRESS)
    commands = parser.add_subparsers(dest="action", required=True)
    add = commands.add_parser("submit")
    add.add_argument("--kind", choices=REQUIRED, default="training")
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
        print(q.submit(argv, kind=args.kind, name=args.name, retries=args.retries))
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
