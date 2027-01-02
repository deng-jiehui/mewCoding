"""Regrade saved MBPP retries in disposable workers and verify the frozen paired totals."""
from concurrent.futures import ThreadPoolExecutor
import json
import math
from pathlib import Path
import shutil
import sys
import tempfile

from scripts.own_eval import retry_run as run
from scripts.own_eval.mbpp_audit import read, verify_action

PLAN = "b9c78a7b84ff1a41073a0071101f66fd7204286ebc1e487e52b603f0c03cd3f6"


def replay(folder, item, row, deps, tok):
    expected = read(folder / "done.json")
    names = ["first", *(run.ARMS if expected["status"] == "compared" else ())]
    with tempfile.TemporaryDirectory() as temp:
        out = Path(temp)
        for name in names:
            src = folder / (name + ".json")
            verify_action(read(src))
            shutil.copyfile(src, out / src.name)
        result = run.task(out, item, row["text"], row["test_list"], deps, None, tok)
        if result != expected or any(read(folder / p.name) != read(p) for p in out.glob("*-score.json")):
            raise ValueError(f"Per-task replay drift for {item['id']}")
    return result


def paired_p(gain, loss):
    n = gain + loss
    return min(1., 2 * sum(math.comb(n, i) for i in range(min(gain, loss)+1)) / 2**n)


def breakdown(matched, arm):
    names = ("visible", "only_visible_passed", "repaired", "hidden_pass", "hidden_gain",
             "regression", "unverified")
    ids = {key: [] for key in names}
    ids["hidden_fixed"] = 0
    for result in matched:
        previous = result["initial"]["outcomes"]
        now = result["records"][arm]["outcomes"]
        if now is None:
            ids["unverified"].append(result["id"])
            continue
        if len(now) != 3 or len(previous) != 3 or previous[0]:
            raise ValueError("Unexpected trigger or inventory")
        ids["hidden_fixed"] += sum(b and not a for a, b in zip(previous[1:], now[1:], strict=True))
        flags = (now[0], now[0] and not all(now[1:]), all(now), all(now[1:]),
                 all(now[1:]) and not all(previous[1:]),
                 any(a and not b for a, b in zip(previous[1:], now[1:], strict=True)))
        for name, yes in zip(names[:-1], flags, strict=True):
            if yes:
                ids[name].append(result["id"])
    return ids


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
    if len(jobs) != 61 or set(folder.glob("*/done.json")) != {d / "done.json" for d, _, _ in jobs}:
        raise ValueError("Incomplete cohort")
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda job: replay(*job, deps, tok), jobs))
    summary = run.summary(items, results)
    if summary != read(folder / "done.json"):
        raise ValueError("Summary drift")
    matched = [r for r in results if r["status"] == "compared"]
    for a in run.ARMS:
        counts = summary["arms"][a]
        detail = breakdown(matched, a)
        if any(counts[k] != (len(v) if isinstance(v, list) else v) for k, v in detail.items() if k in counts):
            raise ValueError("Assertion totals disagree")
        counts["detail"] = detail
    for pair in summary["pairs"].values():
        pair["exact_p"] = paired_p(pair["gain"], pair["loss"])
    return summary


if __name__ == "__main__":
    print(json.dumps(audit(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()), sort_keys=True))
