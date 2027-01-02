"""Replay 038 against the frozen controls, scores and generation metadata, without GPU work."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shutil
import sys
import tempfile

from scripts.own_eval import rewrite_run as run
from scripts.own_eval.mbpp_audit import read, verify_action
from scripts.own_eval.retry_audit import breakdown

PLAN = "a30dfa1d46d034cf70eae320f04961287adec967c24a8920b06f6157b6ca2265"


def replay(folder, item, row, deps, tok):
    expected = read(folder / "done.json")
    names = ["first", *(run.ARMS if expected["status"] == "compared" else ())]
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp)
        for name in names:
            src = folder / f"{name}.json"
            verify_action(read(src))
            shutil.copyfile(src, out / src.name)
        result = run.task(out, item, row["text"], row["test_list"], deps, None, tok)
        if result != expected or any(read(folder / p.name) != read(p) for p in out.glob("*-score.json")):
            raise ValueError(f"Replay mismatch on {item['id']}")
    return result


def detail(results):
    matched = [r for r in results if r["status"] == "compared"]
    outcomes = {arm: breakdown(matched, arm) for arm in run.ARMS}
    reference = outcomes["rewrite_feedback"]
    pairs = {}
    for arm in run.CONTROLS:
        other = outcomes[arm]
        unknown = set(reference["unverified"] + other["unverified"])
        gains = set(reference["repaired"]) - set(other["repaired"]) - unknown
        losses = set(other["repaired"]) - set(reference["repaired"]) - unknown
        pairs[arm] = dict(gains=sorted(gains), losses=sorted(losses),
                          unknown=sorted(unknown),
                          new_regression=sorted(set(reference["regression"]) - set(other["regression"]) - unknown))
    return dict(outcomes=outcomes, pairs=pairs)


def audit(root, folder):
    plan = read(run.checked(root / "verify.json", PLAN))
    if (read(folder / "context.json") != dict(plan=PLAN, runner=run.runner())
            or plan["identity"] != run.screen.runtime()):
        raise ValueError("Changed runner")
    guard, deps, tok = run.cpu.setup(root)
    rows, raw = run.screen.prepare(root, tok)
    items = plan["items"]
    if guard != plan["guard"] or [i["id"] for i in items] != run.screen.ids():
        raise ValueError("Changed panel")
    jobs = []
    for item, original, row in zip(items, raw, rows, strict=True):
        if original["status"] == "check_reference":
            ok = item["controls"] == [[True]*3]*2
            original.update(status="verified" if ok else "reference_unverified", controls=item["controls"])
        if original != item:
            raise ValueError("Changed eligibility")
        if item["status"] == "verified":
            jobs.append((folder / str(item["id"]), item, row))
    if len(jobs) != 56 or set(folder.glob("*/done.json")) != {d / "done.json" for d, _, _ in jobs}:
        raise ValueError("Incomplete cohort")
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda job: replay(*job, deps, tok), jobs))
    report = run.summary(items, results)
    if report != read(folder / "done.json"):
        raise ValueError("Summary drift")
    report.update(detail(results))
    return report


if __name__ == "__main__":
    print(json.dumps(audit(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()), sort_keys=True))
