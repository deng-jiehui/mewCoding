"""Replay 036 in fresh isolated scorers without sampling or modifying queue output."""
import ast
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shutil
import sys
import tempfile

from scripts.own_eval import mbpp_run as run

PLAN = "c08092d95fced84ac3ba25380ff896379859c0c0c96d5071a1e7e0243f69ec1d"


def read(path):
    return json.loads(path.read_bytes())


def verify_action(action):
    if action["truncated"] and (action["text"] or not action.get("partial") or action["outputs"] != 320):
        raise ValueError("Missing diagnostic or executable truncation")


def replay(folder, item, row, deps, tok):
    expected = read(folder / "done.json")
    names = ["first", *(run.fmt.ARMS if expected["status"] == "compared" else ())]
    with tempfile.TemporaryDirectory() as temp:
        out = Path(temp)
        for name in names:
            src = folder / (name + ".json")
            verify_action(read(src))
            shutil.copyfile(src, out / src.name)
        result = run.task(out, item, row["text"], row["test_list"], deps, None, tok)
        if result != expected or any(read(folder / p.name) != read(p) for p in out.glob("*-score.json")):
            raise ValueError("Per-task score drift")
    return result


def equivalent(code, action):
    args = run.fmt.arguments(action["text"], True)
    lines = code.splitlines(keepends=True)
    if not 1 <= args["first"] <= args["last"] <= len(lines):
        return False
    lines[args["first"]-1:args["last"]] = [args["new_string"]]
    try:
        return ast.dump(ast.parse(code)) == ast.dump(ast.parse("".join(lines)))
    except SyntaxError:
        return False


def audit(root, folder):
    context = read(folder / "context.json")
    plan = read(run.checked(root / "verify.json", PLAN))
    if context != dict(plan=PLAN, runner=run.fmt.pilot.digest(run.__file__)) or plan["identity"] != run.cpu.runtime():
        raise ValueError("Changed runner")
    guard, deps, tok = run.cpu.setup(root)
    items = plan["items"]
    if guard != plan["guard"] or [i["id"] for i in items] != run.panel.task_ids():
        raise ValueError("Changed controls or split")
    jobs = [(folder / str(item["id"]), item, row) for item, row in zip(items, run.panel.rows(root), strict=True)
            if item["status"] == "verified"]
    if len(jobs) != 40 or set(folder.glob("*/done.json")) != {d / "done.json" for d, _, _ in jobs}:
        raise ValueError("Incomplete cohort")
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda job: replay(*job, deps, tok), jobs))
    summary = run.summary(items, results)
    if summary != read(folder / "done.json"):
        raise ValueError("Aggregate drift")
    compared = [r for r in results if "records" in r]
    summary["first_pass_histogram"] = dict(Counter(sum(r["initial"]["outcomes"]) for r in compared))
    for arm in run.fmt.ARMS:
        records = [(r, r["records"][arm]) for r in compared]
        wins = [r["id"] for r, a in records if a["score"]["verified_success"]]
        summary["arms"][arm].update(ids=wins, recovered_assertions=sum(
            not x and y for r, a in records if a["outcomes"] is not None
            for x, y in zip(r["initial"]["outcomes"], a["outcomes"], strict=True)))
        if arm.startswith("range"):
            summary["arms"][arm]["rejected_same_ast"] = sum(
                equivalent(run.draft(read(d / "first.json")["text"]), read(d / f"{arm}.json"))
                for r, a in records if a["status"] == "rejected_edit" for d in [folder / str(r["id"])])
    return summary


if __name__ == "__main__":
    print(json.dumps(audit(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()), sort_keys=True))
