"""Replay 039 without resampling, distinguishing source doctests from unit tests."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shutil
import sys
import tempfile

from scripts.own_eval import repo_run as run
from scripts.own_eval.mbpp_audit import read, verify_action

PLAN = "c4401329715b3e750030a5a6fa654ee070f605852762e6fa4a7fa6d2f5ed3c04"


def split(inventory, before, after):
    all_ids = set(inventory)
    units = {k for k in all_ids if k.startswith("test_inflection.py::")}
    docs = {k for k in all_ids if k.startswith("inflection/__init__.py::")}
    if len(inventory) != 467 or len(units) != 455 or len(docs) != 12 or units | docs != all_ids:
        raise ValueError("Unexpected test inventory")
    old, new = set(before), set(after)
    if not (old | new) <= all_ids:
        raise ValueError("Unknown outcome")
    return {name: dict(passed=len(keys-new), fixed=len(keys & (old-new)), lost=len(keys & (new-old)))
            for name, keys in (("suite", all_ids), ("unit", units), ("doc", docs))}


def replay(folder, item, task, files, inventory, deps, tok):
    expected = read(folder / "done.json")
    names = ["first", *(run.rewrite.ARMS if expected["status"] == "compared" else ())]
    with tempfile.TemporaryDirectory() as temp:
        sub = Path(temp)
        for name in names:
            src = folder / f"{name}.json"
            verify_action(read(src))
            shutil.copyfile(src, sub / src.name)
        result = run.collect(sub, item, task, files, inventory, deps, None, tok)
        if result != expected or any(read(folder / p.name) != read(p) for p in sub.glob("*-score.json")):
            raise ValueError("Per-task replay drift")
    return result


def audit(root, folder):
    plan = read(run.checked(root / "verify.json", PLAN))
    if (read(folder / "context.json") != dict(plan=PLAN, runner=run.fmt.pilot.digest(run.__file__))
            or plan["identity"] != run.env.runtime()):
        raise ValueError("Changed program")
    repos, tasks = run.env.inputs(root)
    guard, deps, tok = run.cpu.setup(root)
    items = plan["items"]
    cohort = [i for i in items if i["status"] == "verified"]
    if (guard != plan["guard"] or len(items) != 16 or [i["index"] for i in cohort] != [5, 6, 7]
            or set(folder.glob("*/done.json")) != {folder / str(i["index"]) / "done.json" for i in cohort}):
        raise ValueError("Changed cohort or controls")
    inventory = plan["inventory"][1]
    files = repos[1][1]
    original = run.env.outcomes(files, deps)
    if sorted(original) != inventory or not all(original.values()):
        raise ValueError("Clean baseline drift")

    def check(item):
        i = item["index"]
        return replay(folder / str(i), item, tasks[i], files, inventory, deps, tok)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(check, cohort))
    report = run.summary(items, results)
    if report != read(folder / "done.json"):
        raise ValueError("Changed aggregate")
    detail = {}
    for result in results:
        initial = result["initial"]
        old = initial["failed"]
        records = {"first": initial, **result.get("records", {})}
        detail[tasks[result["index"]]["name"]] = {
            name: dict(visible=r["visible"], **split(inventory, old, r["failed"]))
            for name, r in records.items() if r["status"] == "verified"}
    return dict(report, detail=detail, first_cost={k: sum(r["first_cost"][k] for r in results)
                                                 for k in ("inputs", "outputs", "seconds")})


if __name__ == "__main__":
    print(json.dumps(audit(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()), sort_keys=True))
