"""V2 评测侧断言，独立进程执行，不向任务目录复制答案。"""

import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile


def raises(function, error=ValueError):
    try:
        function()
    except error:
        return True
    return False


def check(workspace, ident):
    sys.path.insert(0, str(workspace))
    rows = []

    def record(name, kind, function):
        try:
            passed, error = bool(function()), None
        except Exception as exc:
            passed, error = False, f"{type(exc).__name__}: {exc}"
        rows.append({"name": name, "kind": kind,
                     "passed": passed, "error": error})

    if ident == "repair-config-precedence":
        from service.api import request
        from service.cli import execute
        from service.worker import execute as worker

        for value in (8, 19):
            with tempfile.TemporaryDirectory() as directory:
                config = Path(directory) / "config.json"
                config.write_text(json.dumps({"timeout": value}))
                record(f"cli-project-{value}", "target", lambda:
                       execute(["--config", str(config)])["timeout"] == value)
                record(f"worker-project-{value}", "target", lambda:
                       worker({"timeout": value}, {})["timeout"] == value)
                for explicit in (30, 7):
                    record(f"cli-explicit-{value}-{explicit}",
                           "preserved", lambda:
                           execute(["--config", str(config), "--timeout",
                                    str(explicit)])["timeout"] == explicit)
                    record(f"worker-explicit-{value}-{explicit}",
                           "preserved", lambda:
                           worker({"timeout": value}, {"timeout": explicit})[
                               "timeout"] == explicit)
        record("defaults", "preserved", lambda:
               execute([])["timeout"] == worker({}, {})["timeout"]
               == request()["timeout"] == 30)
        record("api-project", "preserved", lambda:
               request({"timeout": 11})["timeout"] == 11)
        for invalid in (-1, 0, "5", True):
            record(f"invalid-api-{invalid!r}", "preserved", lambda v=invalid:
                   raises(lambda: request({}, timeout=v)))
            record(f"invalid-worker-{invalid!r}",
                   "preserved", lambda v=invalid:
                   raises(lambda: worker({}, {"timeout": v})))
        project = {"timeout": 8}
        record("no-mutation", "preserved", lambda:
               request(project, timeout=15)["timeout"] == 15
               and request(project)["timeout"] == 8
               and project == {"timeout": 8})
    elif ident == "repair-tenant-pagination":
        from catalog.service import page

        original = json.loads((workspace / "data/items.json").read_text())
        extra = [{"id": f"{tenant}{i:02}", "tenant": tenant,
                  "created_at": f"2026-02-{i // 3 + 1:02}"}
                 for i in range(9) for tenant in ("B", "A")]

        def traverse(data, tenant, size):
            output, cursor = [], None
            for _ in range(len(data) + 2):
                part = page(data, tenant, size, cursor)
                assert len(part["items"]) <= size
                output.extend(part["items"])
                cursor = part["next_cursor"]
                if cursor is None:
                    break
                assert isinstance(cursor, str) and cursor
            else:
                return False
            expected = sorted([r for r in data if r["tenant"] == tenant],
                              key=lambda r: (r["created_at"], r["id"]))
            return output == expected

        for name, data in (("fixture", original), ("alternate", extra[::-1])):
            for size in (1, 2, 3):
                for tenant in ("A", "B"):
                    record(f"{name}-{tenant}-{size}", "target", lambda:
                           traverse(data, tenant, size))
        record("empty", "preserved", lambda:
               page(original, "missing") == {"items": [], "next_cursor": None})
        for size in (0, -1, 101, True):
            record(f"invalid-size-{size}", "preserved", lambda s=size:
                   raises(lambda: page(original, "A", s)))
        record("invalid-cursor", "preserved", lambda:
               raises(lambda: page(original, "A", 2, "not-a-cursor")))
        saved = copy.deepcopy(original)
        record("isolation-and-input", "preserved", lambda:
               all(row["tenant"] == "A"
                   for row in page(original, "A")["items"])
               and original == saved)
    elif ident == "repair-resume-delivery":
        from pipeline import checkpoint, identity, sink
        from pipeline.runner import run

        data = json.loads((workspace / "data/events.json").read_text())

        def invoke(directory, size, stop=None, stop_id=None, input_path=None):
            args = [sys.executable, "-B", "-X", "utf8", "-m", "pipeline.cli",
                    "--state", str(directory), "--batch-size", str(size)]
            if stop:
                args += ["--stop", stop, "--stop-id", stop_id]
            if input_path:
                args += ["--input", str(input_path)]
            return subprocess.run(args, cwd=workspace, capture_output=True,
                                  text=True, encoding="utf-8", timeout=8,
                                  check=False)

        def normal():
            with tempfile.TemporaryDirectory() as directory:
                return (invoke(directory, 2).returncode == 0
                        and sink.events(directory) == data
                        and checkpoint.read(directory) == len(data)
                        and invoke(directory, 3).returncode == 0
                        and sink.events(directory) == data)

        record("normal-and-restart", "preserved", normal)

        def interrupted(stop, event_id, second_size):
            with tempfile.TemporaryDirectory() as directory:
                failed = invoke(directory, 2, stop, event_id)
                accepted = sink.events(directory)
                offset = checkpoint.read(directory)
                expected_accepted = data[:next(i for i, e in enumerate(data)
                                              if e["id"] == event_id)
                                         + int(stop == "after_accept")]
                expected_checkpoint = (
                    len(expected_accepted) - int(stop == "after_accept")
                )
                return (failed.returncode != 0 and "INJECTED_" in failed.stderr
                        and accepted == expected_accepted
                        and offset == expected_checkpoint
                        and invoke(directory, second_size).returncode == 0
                        and sink.events(directory) == data
                        and checkpoint.read(directory) == len(data))

        for stop in ("before_accept", "after_accept"):
            for event_id in ("e2", "e4"):
                record(f"{stop}-{event_id}-rebatch", "target", lambda:
                       interrupted(stop, event_id, 3))
        record("stable-business-key", "target", lambda:
               identity.key(data[0], 0) == identity.key(data[0], 4))
        record("invalid-batch", "preserved", lambda:
               raises(lambda: run([], "unused", 0)))

        def empty():
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "empty.json"
                path.write_text("[]")
                return (invoke(directory, 2, input_path=path).returncode == 0
                        and not sink.events(directory))

        record("empty", "preserved", empty)
    else:
        raise ValueError("未知 V2 修复题")
    return rows


if __name__ == "__main__":
    try:
        checks = check(Path(sys.argv[1]).resolve(), sys.argv[2])
    except Exception as exc:
        checks = [{"name": "load", "kind": "target", "passed": False,
                   "error": f"{type(exc).__name__}: {exc}"}]
    print(json.dumps({"checks": checks}, ensure_ascii=False))
    sys.exit(0 if checks and all(row["passed"] for row in checks) else 1)
