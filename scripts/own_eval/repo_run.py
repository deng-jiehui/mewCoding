"""039. Compare equal-budget function rewrites on independently gated repository test suites."""
from collections import Counter
import json
import os
from pathlib import Path
import sys

from scripts.gpu_queue import TEMPFAIL, ready_for_load
from scripts.own_eval import repo_check as env, rewrite_run as rewrite
from scripts.own_eval.mbpp_run import INVALID, cached, checked, cpu, digest, draft, fmt, freeze


def evaluate(files, task, action, deps, inventory):
    if action["truncated"]:
        return dict(status="truncated")
    try:
        code = draft(action["text"])
        candidate = env.replace(files, task, code)
    except INVALID:
        return dict(status="rejected")
    try:
        visible = env.visible(candidate, task, deps)
        hidden = env.outcomes(candidate, deps)
        if sorted(hidden) != inventory:
            return dict(status="unverified")
    except (ValueError, TimeoutError):
        return dict(status="unverified")
    return dict(status="verified", visible=visible, failed=sorted(k for k, ok in hidden.items() if not ok))


def grade(files, task, action, deps, inventory, before):
    result = evaluate(files, task, action, deps, inventory)
    # Rejected or incomplete output leaves the previous function in place.
    final = before if result["status"] in ("truncated", "rejected") else result
    record = dict(result, **{k: action[k] for k in ("inputs", "outputs", "seconds")})
    if final["status"] == "unverified":
        return record
    old, new = set(before["failed"]), set(final["failed"])
    return dict(record, example_pass=final["visible"], suite_pass=not new,
                solved=final["visible"] and not new, fixed=len(old-new),
                lost=len(new-old), regression=bool(new-old))


def collect(sub, item, task, files, inventory, deps, model, tok):
    sub.mkdir(parents=True, exist_ok=True)
    prompt, meta = cpu.prompt(tok, task["description"], task["signature"])
    if meta != item["prompt"]:
        raise ValueError("First prompt drift")
    first = fmt.sample(sub / "first.json", model, tok, prompt, meta)
    key = digest(json.dumps([item, task, first], sort_keys=True))
    base = cached(sub / "first-score.json", key, lambda: evaluate(files, task, first, deps, inventory))
    result = dict(index=item["index"], initial=base, status=base["status"],
                  first_cost={k: first[k] for k in ("inputs", "outputs", "seconds")})
    if base["status"] != "verified":
        return result
    if base["visible"]:
        return dict(result, status="visible_pass")
    variants = rewrite.prompts(tok, task["description"], task["signature"], draft(first["text"]), task["example"])
    if variants["blind"] != (prompt, meta):
        raise ValueError("Changed blind prompt")
    if any(p["tokens"] > fmt.ROOM for _, p in variants.values()):
        return dict(result, status="overflow")
    actions = {a: rewrite.prev.retry(sub / f"{a}.json", model, tok, *variants[a]) for a in rewrite.ARMS}
    records = {}
    for arm, action in actions.items():
        score_key = digest(json.dumps([key, arm, action], sort_keys=True))
        records[arm] = cached(sub / f"{arm}-score.json", score_key,
                              lambda: grade(files, task, action, deps, inventory, base))
    return dict(result, status="compared", records=records)


def summary(items, results):
    matched = [r["records"] for r in results if r["status"] == "compared"]
    counts = {}
    for arm in rewrite.ARMS:
        records = [r[arm] for r in matched]
        counts[arm] = dict(status=dict(Counter(x["status"] for x in records)),
                           **{k: sum(r.get(k, 0) for r in records) for k in
                              ("example_pass", "suite_pass", "solved", "fixed", "lost", "regression",
                               "inputs", "outputs", "seconds")})
    return dict(frozen=len(items), eligible=len(results), compared=len(matched), optimizer_steps=0,
                calls=len(results)+len(rewrite.ARMS)*len(matched),
                first_solved=sum(r["status"] == "visible_pass" and not r["initial"]["failed"] for r in results),
                first_status=dict(Counter(r["status"] for r in results)), arms=counts)


def main(root, expected, runner):
    plan = json.loads(checked(root / "verify.json", expected).read_bytes())
    if fmt.pilot.digest(__file__) != runner or plan["identity"] != env.runtime():
        raise ValueError("Changed program")
    repos, tasks = env.inputs(root)
    guard, deps, tok = cpu.setup(root)
    items = plan["items"]
    if guard != plan["guard"] or [x["index"] for x in items] != list(range(len(tasks))):
        raise ValueError("Control mismatch")
    cohort = [x for x in items if x["status"] == "verified"]
    if not cohort:
        raise ValueError("No verified tasks")
    for item in cohort:
        task = tasks[item["index"]]
        i = task["repo"]
        if not (plan["pairs"][i]["ok"] and plan["inventory"][i] and item["detected"] > 0):
            raise ValueError("Unverified repository")
    folder = Path(os.environ["MEW_JOB_DIR"]) / "repo"
    folder.mkdir(parents=True, exist_ok=True)
    freeze(folder / "context.json", dict(plan=expected, runner=runner))
    if not ready_for_load("inference"):
        raise SystemExit(TEMPFAIL)
    model = fmt.pilot.load_model(root.parent.parent / "Qwen3.5-4B")
    results = []
    for item in cohort:
        task = tasks[item["index"]]
        i = task["repo"]
        sub = folder / str(item["index"])
        result = collect(sub, item, task, repos[i][1], plan["inventory"][i], deps, model, tok)
        results.append(fmt.pilot.save(sub / "done.json", result))
        print(len(results), item["index"], result["status"], flush=True)
    print(fmt.pilot.save(folder / "done.json", summary(items, results)), flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve(), *sys.argv[2:])
