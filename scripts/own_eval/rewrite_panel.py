"""038. Reserved training IDs for the independent full-function retry comparison."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys

from scripts.own_eval import retry_run as prev
from scripts.own_eval.mbpp_run import checked, cpu, digest, fmt, freeze, panel

IDS = "73b087e29e294426be1efb0445bbe45c868b81e9d8f6d4ae978ebaa8ee6fb958"


def ids():
    return sorted(range(601, 975), key=lambda n: digest(f"mew-mbpp-v1:{n}"))[160:256]


def runtime():
    return dict(previous=prev.screen.runtime(), runner=prev.runner(), ids=IDS, panel=fmt.pilot.digest(__file__))


def prepare(root, tok):
    import pyarrow.parquet as pq

    first = root.parent / "qwen35-036"
    old = root.parent / "qwen35-037"
    selected = json.loads(checked(root / "ids.json", IDS).read_bytes())
    earlier = json.loads(checked(old / "ids.json", prev.screen.IDS).read_bytes())
    if earlier != prev.screen.ids() or selected != ids() or set(selected) & set(panel.task_ids() + earlier):
        raise ValueError("Changed or overlapping panel")
    data = pq.read_table(checked(first / "train.parquet", panel.TRAIN),
                         filters=[("task_id", "in", earlier + selected)]).to_pylist()
    index = {r["task_id"]: r for r in data}
    if sorted(r["task_id"] for r in data) != sorted(earlier + selected):
        raise ValueError("Invalid train inventory")
    seen = prev.screen.previous_keys(panel.rows(first) + [index[k] for k in earlier])
    rows = [index[k] for k in selected]
    items = cpu.prepare(rows, seen | panel.previous_issues(root.parent), tok)
    for row, item in zip(rows, items, strict=True):
        if item["status"] == "check_reference" and len(set(map(prev.screen.input_key, row["test_list"]))) != 3:
            item["status"] = "duplicate_input"
    return rows, items


def verify(root):
    start = runtime()
    guard, deps, tok = cpu.setup(root)
    rows, items = prepare(root, tok)

    def verify_reference(pair):
        row, item = pair
        if item["status"] == "check_reference":
            outcomes = [panel.score(row["code"], item["signature"], row["test_list"], deps) for _ in range(2)]
            item.update(controls=outcomes, status="verified" if outcomes == [[True]*3]*2
                        else "reference_unverified")

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(verify_reference, zip(rows, items, strict=True)))
    if start != runtime():
        raise ValueError("Runtime changed during preflight")
    return dict(identity=start, guard=guard, items=items)


if __name__ == "__main__":
    root = Path(sys.argv[1]).resolve()
    print(freeze(root / "ids.json", ids()))
    plan = verify(root)
    print(Counter(i["status"] for i in plan["items"]))
    print(freeze(root / "verify.json", plan))
