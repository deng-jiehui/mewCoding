"""Check two full upstream runs before accessing the task-specific test labels."""
import json
from pathlib import Path
import sys
import tarfile
import zipfile

from scripts.freeze_smith_panel import freeze
from scripts.own_eval import offline_panel as panel
from scripts.own_eval.sandbox import HERE, checked, digest, packages, run, source
from scripts.own_eval.verify import CONTROL, controls, identity

TASKS = "7d1755f4f20f638341101a2f38f93e3804551928ee429e26fcfeae10850dfe08"
SCREEN = "5bee3502c6887286935c69bfb85d682fa87ae57a80195d9fb054ddfe47802f8e"
SOURCES = "f0b26cf64ed215cc6ac65319a2562d9d12ef24e57c188029e5952c2b65ff2de1"


def dependencies(root, base, additions):
    libs = base.copy()
    for name, sha in additions.items():
        path = checked(root / name, sha)
        if path.name == "sgmllib3k-1.0.0.tar.gz":
            with tarfile.open(path) as archive:
                entry = archive.getmember("sgmllib3k-1.0.0/sgmllib.py")
                if not entry.isfile() or entry.size > 128 * 1024 or "sgmllib.py" in libs:
                    raise ValueError("Invalid sgmllib source")
                libs["sgmllib.py"] = archive.extractfile(entry).read()
        else:
            with zipfile.ZipFile(path) as archive:
                for key in archive.namelist():
                    if key.endswith((".py", ".pem", "/METADATA")):
                        if key in libs:
                            raise ValueError("Dependency collision")
                        libs[key] = archive.read(key)
    return libs


def pair(files, libs):
    checks = []
    for _ in range(2):
        try:
            # No test path filter. Use the upstream project's default pytest discovery.
            report = run(files, libs, ".")
            checks.append(dict(exit=report["exit"], invalid=sorted(report["invalid"]),
                               outcomes=report["outcomes"]))
        except (TimeoutError, ValueError) as exc:
            checks.append(dict(error=str(exc)[-1400:]))
    first, second = checks
    reproducible = "error" not in first and first == second
    ok = (reproducible and first["exit"] == 0 and not first["invalid"]
          and set(first["outcomes"].values()) == {"passed"})
    left, right = (set(x.get("outcomes", {})) for x in checks)
    return dict(ok=ok, reproducible=reproducible, left_only=len(left-right),
                right_only=len(right-left), checks=checks)


def control_row(runs):
    import pyarrow.parquet as pq

    shards = [checked(runs / "qwen35-022" / f"train-{i:05d}-of-00011.parquet", sha)
              for i, sha in panel.TRAIN.items()]
    control, = pq.read_table(shards, columns=["instance_id", "FAIL_TO_PASS", "PASS_TO_PASS"],
                             filters=[("instance_id", "=", CONTROL)]).to_pylist()
    return control


def runtime():
    return dict(worker=identity(), runner=digest(__file__), panel=digest(panel.__file__),
                tasks=TASKS, screen=SCREEN, sources=SOURCES)


def verify(root):
    start = runtime()
    tasks, screen = panel.panel(root.parent)
    if (tasks != json.loads(checked(root / "tasks.json", TASKS).read_bytes())
            or screen != json.loads(checked(root / "screen.json", SCREEN).read_bytes())):
        raise ValueError("Changed selection")
    manifest = json.loads(checked(HERE / "offline_sources.json", SOURCES).read_bytes())
    for name, sha in manifest["codecs"].items():
        checked(Path("/usr/lib/python3.12/lib-dynload") / name, sha)
    pins = manifest["sources"]
    base = packages(root.parent)
    guard = controls(root.parent, base, control_row(root.parent))
    items = []
    for i, (repo, pin) in enumerate(zip(panel.REPOS, pins, strict=True)):
        if not pin["rev"].startswith(repo.rsplit(".", 1)[1]):
            raise ValueError("Unmatched upstream revision")
        files = source(root / "upstream" / f"{i}.tgz", pin["sha"], pin["rev"])
        if not files.get("LICENSE.txt" if i == 0 else "LICENSE"):
            raise ValueError("Missing license")
        result = pair(files, dependencies(root, base, pin["wheels"]))
        items.append(dict(index=i, repo=repo, **result))
        print(i, repo, result["ok"], [len(x.get("outcomes", {})) for x in result["checks"]], flush=True)
    if start != runtime():
        raise ValueError("Runtime drift")
    statuses = [dict(index=i, upstream=i // 4,
                     status="needs_baseline" if items[i // 4]["ok"] else "upstream_unverified")
                for i in range(len(tasks))]
    return dict(identity=start, controls=guard, frozen=len(tasks), items=items, tasks=statuses)


if __name__ == "__main__":
    print(freeze(Path(sys.argv[2]), verify(Path(sys.argv[1]).resolve())))
