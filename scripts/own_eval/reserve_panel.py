"""042. Preflight the unused MBPP train slice for paired, inference-only reserve jobs."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys

from scripts.own_eval import rewrite_run as run
from scripts.own_eval.mbpp_run import checked, cpu, fmt, freeze, panel

SEEDS = tuple(42 + i * 100 for i in range(8))
MODELS = ("base", "r8", "r7_control", "r7_replacement")
ADAPTERS = {
    "r8": ("qwen35-009/round-08/adapter",
           "768553eeb1a58e62d6f69abaca0e47e39be0dd79e433128e8d2395c206ce9eb3",
           "796e00c3a35010e030db9dbdfed77e5891b1be563e02b3b7e8f4119b48f60fa3"),
    "r7_control": ("qwen35-006/matched/control/adapter",
                   "b25058123de62d16220edb059564ca18fcb34643b7db1e12cc51d5cba00dc71a",
                   "2c38163d7ebe003a22c392fa6b6085a1450bed37ed224030a0855c1d0878f2f3"),
    "r7_replacement": ("qwen35-006/matched/replacement/adapter",
                       "b25058123de62d16220edb059564ca18fcb34643b7db1e12cc51d5cba00dc71a",
                       "59ff14d5a7e2d9f77ddb6ef28a923e02c26c6e530b8c744d56e1a371c8f4b9d5"),
}


def adapter(runs, model):
    path, config, weights = ADAPTERS[model]
    base = runs / path
    checked(base / "adapter_config.json", config)
    checked(base / "adapter_model.safetensors", weights)
    return base


def runtime():
    return dict(previous=run.screen.runtime(), runner=run.runner(), panel=fmt.pilot.digest(__file__),
                seeds=list(SEEDS), models=list(MODELS))


def ids():
    return sorted(range(601, 975), key=lambda n: run.digest(f"mew-mbpp-v1:{n}"))[256:]


def prepare(root, tok):
    import pyarrow.parquet as pq

    runs = root.parent
    old = run.prev.screen
    used = []
    for batch, sha, expected in (("036", panel.IDS, panel.task_ids()),
                                 ("037", old.IDS, old.ids()), ("038", run.screen.IDS, run.screen.ids())):
        keys = json.loads(checked(runs / f"qwen35-{batch}/ids.json", sha).read_bytes())
        if keys != expected:
            raise ValueError("Changed historical panel")
        used.extend(keys)
    if len(ids()) != 118 or sorted(used + ids()) != list(range(601, 975)):
        raise ValueError("Train split overlap")
    path = checked(runs / "qwen35-036/train.parquet", panel.TRAIN)
    data = pq.read_table(path, use_threads=False).to_pylist()
    if sorted(row["task_id"] for row in data) != list(range(601, 975)):
        raise ValueError("Wrong inventory")
    by_id = {r["task_id"]: r for r in data}
    seen = old.previous_keys([by_id[n] for n in used]) | panel.previous_issues(runs)
    rows = [by_id[n] for n in ids()]
    items = cpu.prepare(rows, seen, tok)
    for row, item in zip(rows, items, strict=True):
        if item["status"] == "check_reference" and len(set(map(old.input_key, row["test_list"]))) != 3:
            item["status"] = "duplicate_input"
    return rows, items


def verify(root):
    before = runtime()
    for model in ADAPTERS:
        adapter(root.parent, model)
    guard, deps, tok = cpu.setup(root)
    rows, items = prepare(root, tok)

    def check(pair):
        row, item = pair
        if item["status"] == "check_reference":
            results = [panel.score(row["code"], item["signature"], row["test_list"], deps) for _ in range(2)]
            item.update(controls=results, status="verified" if results == [[True]*3]*2
                        else "reference_unverified")

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(check, zip(rows, items, strict=True)))
    if before != runtime():
        raise ValueError("Runtime changed")
    return dict(identity=before, guard=guard, items=items)


if __name__ == "__main__":
    root = Path(sys.argv[1]).resolve()
    print(freeze(root / "ids.json", ids()))
    plan = verify(root)
    print(Counter(item["status"] for item in plan["items"]))
    print(freeze(root / "verify.json", plan))
