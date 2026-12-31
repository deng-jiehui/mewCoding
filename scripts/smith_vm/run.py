"""Sequential, CPU-only, resumable local evaluation. No trajectory commands are executed."""
import fcntl
import hashlib
import json
from pathlib import Path
import subprocess
import time

from score import decode, grade


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def save(path, value):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, sort_keys=True, indent=2)+"\n")
    temp.replace(path)


def run(label, entry, lock):
    path = Path("images", label+".cpio")
    if sha(path) != entry["hash"]:
        raise ValueError("Guest image changed")
    report = Path("results", label+".json")
    if report.exists():
        row = json.loads(report.read_text())
        if row["lock"] != lock:
            raise ValueError("Stale result")
        raw = Path("results", label+".log")
        if sha(raw) != row["serial"]:
            raise ValueError("Stale guest log")
        return grade(entry["tests"], decode(raw.read_bytes()))
    raw = report.with_suffix(".log")
    print("start", label, time.strftime("%FT%T%z"), flush=True)
    start = time.monotonic()
    with raw.open("wb") as f:
        subprocess.run(["/usr/bin/python3", "-I", "bin/guard.py", str(path)], timeout=1850,
                       env={"PATH": "/usr/bin:/bin"}, stdin=subprocess.DEVNULL, stdout=f,
                       stderr=subprocess.STDOUT, check=True)
    result = grade(entry["tests"], decode(raw.read_bytes()))
    save(report, dict(lock=lock, serial=sha(raw), seconds=time.monotonic()-start, grade=result))
    print(label, result, flush=True)
    return result


def main():
    with open("run.lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        subprocess.run(["sha256sum", "--quiet", "-c", "locked.sha256"], check=True)
        lock = sha(Path("locked.sha256"))
        plan = json.loads(Path("plan.json").read_text())
        Path("results").mkdir(exist_ok=True)
        for label, field in (("bad", "baseline"), ("good", "success")):
            if not run(label, plan[label], lock)[field]:
                raise RuntimeError("Control did not reproduce")
        print("controls passed", flush=True)
        results = {}
        for i in (3, 4, 0, 5, 1, 2, 6):
            if f"{i}-base" not in plan:
                continue
            rows = {}
            for arm in ("base", "prior", "final"):
                label = f"{i}-{arm}"
                try:
                    rows[arm] = run(label, plan[label], lock)
                except (subprocess.SubprocessError, ValueError) as exc:
                    print(label, type(exc).__name__, flush=True)
                    rows[arm] = {"incomplete": True}
            valid = rows["base"].get("baseline", False)
            recovered = valid and rows["final"].get("success", False)
            results[i] = dict(rows=rows, repair=recovered,
                              correction=recovered and rows["prior"].get("confirmed_failure", False))
            save(Path("summary.json"), results)
        if any(r.get("incomplete") for v in results.values() for r in v["rows"].values()):
            raise RuntimeError("Incomplete guest runs")
        save(Path("done.json"), dict(lock=lock, report=sha(Path("summary.json"))))


if __name__ == "__main__":
    main()
