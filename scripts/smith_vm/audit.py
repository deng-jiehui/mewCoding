"""Recompute the fixed seven-case report from local serial logs, including separate retries."""
import argparse
import hashlib
import json
from pathlib import Path

from scripts.audit_smith_traces import TRAIN, checked
from scripts.freeze_smith_panel import manifest
from scripts.smith_vm.score import decode, grade

ARMS = ("base", "prior", "final")


def read(path):
    return json.loads(path.read_bytes())


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def require(ok):
    if not ok:
        raise ValueError("Inconsistent replay evidence")


def classify(tests, reports):
    scores = {k: grade(tests, reports[k]) for k in ARMS}
    before, prior, final = (scores[k] for k in ARMS)
    if not before["baseline"] or any(not (s["success"] or s["confirmed_failure"]) for s in (prior, final)):
        status = "unverified"
    elif prior["confirmed_failure"] and final["success"]:
        status = "correction"
    else:
        status = "not_qualified"
    outcomes = {k: reports[k]["outcomes"] for k in ARMS}
    keep = set(tests["PASS_TO_PASS"])
    losses = {k: {t for t in keep if outcomes[k].get(t) == "failed"} for k in ARMS}
    return dict(status=status, scores=scores,
                prior_unfixed=sum(outcomes["prior"].get(t) == "failed" for t in tests["FAIL_TO_PASS"]),
                prior_regressions=sum(outcomes["base"].get(t) == "passed" for t in losses["prior"]),
                final_same_regression_ids=losses["base"] == losses["final"])


def audit_run(folder, tests, panel, provenance):
    done = read(folder/"done.json")
    lock = folder/"locked.sha256"
    require(done["lock"] == digest(lock) and done["report"] == digest(folder/"summary.json"))
    require(lock.read_text().splitlines()[0] == digest(folder/"plan.json")+"  plan.json")
    plan = read(folder/"plan.json")
    summary = read(folder/"summary.json")
    require(set(plan) == {"bad", "good"} | {f"{i}-{arm}" for i in summary for arm in ARMS})

    def replay(label, reference):
        entry = plan[label]
        require(entry["tests"] == reference)
        checked(folder/"images"/(label+".cpio"), entry["hash"])
        result = read(folder/"results"/(label+".json"))
        require(result["lock"] == done["lock"])
        log = checked(folder/"results"/(label+".log"), result["serial"])
        report = decode(log.read_bytes())
        require(grade(reference, report) == result["grade"])
        return report

    control = tests["Suor__funcy.207a7810.func_basic__8p9pyy4c"]
    for label, field in (("bad", "baseline"), ("good", "success")):
        require(grade(control, replay(label, control))[field])
    output = {}
    for i, saved in summary.items():
        require(i in {str(n) for n in range(7)})
        case = panel[int(i)]
        ref = tests[case["instance_id"]]
        reports = {}
        for arm in ARMS:
            key = f"{i}-{arm}"
            row = plan[key]
            identity = (row["rev"], row["test_revision"], row["steps"])
            require(identity == provenance.setdefault(i, identity))
            require(row["test_revision"].startswith(case["repo"].rsplit(".", 1)[1]))
            reports[arm] = replay(key, ref)
        result = classify(ref, reports)
        require(saved["rows"] == result["scores"])
        require(saved["correction"] == (result["status"] == "correction"))
        output[i] = result
    return output


def audit(root, panel_path, runs):
    import pyarrow.parquet as pq

    panel = read(panel_path)
    require(panel == json.loads(json.dumps(manifest(root))))
    cases = panel["candidates"]
    ids = [x["instance_id"] for x in cases]+["Suor__funcy.207a7810.func_basic__8p9pyy4c"]
    shards = [root/f"train-{i:05d}-of-00011.parquet" for i in TRAIN]
    rows = pq.read_table(shards, columns=["instance_id", "FAIL_TO_PASS", "PASS_TO_PASS"],
                         filters=[("instance_id", "in", ids)]).to_pylist()
    require(sorted(x["instance_id"] for x in rows) == sorted(ids))
    tests = {x["instance_id"]: x for x in rows}
    history, provenance = {}, {}
    for run in runs:
        batch = audit_run(run, tests, cases, provenance)
        if not history:
            require(len(batch) == 7)
        for i, entry in batch.items():
            history.setdefault(i, []).append(entry)
    final = {i: entries[-1] for i, entries in history.items()}
    counts = {}
    for status in ("correction", "not_qualified", "unverified"):
        repos = [cases[int(i)]["repo"] for i, row in final.items() if row["status"] == status]
        counts[status] = dict(tasks=len(repos), repos=len(set(repos)))
    return dict(counts=counts, history=history)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("panel", type=Path)
    parser.add_argument("runs", type=Path, nargs="+")
    args = parser.parse_args()
    print(json.dumps(audit(args.root, args.panel, args.runs), indent=2))
