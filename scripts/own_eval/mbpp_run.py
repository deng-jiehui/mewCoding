"""One model-authored draft per admitted training item. Never prompt with tests or outcomes."""
from collections import Counter
import json
import os
from pathlib import Path
import re
import sys

from scripts.freeze_smith_panel import digest, freeze
from scripts.gpu_queue import TEMPFAIL, ready_for_load
from scripts.own_eval import format_run as fmt, mbpp_panel as panel, mbpp_preflight as cpu
from scripts.own_eval.sandbox import checked

INVALID = (SyntaxError, ValueError, TypeError, RecursionError, OverflowError)


def draft(text):
    fence = re.fullmatch(r"\s*```(?:python|py)?[ \t]*\n(.*?)\n```\s*", text, re.S)
    code = (fence[1] if fence else text).rstrip("\n") + "\n"
    if len(code.splitlines()) > 24:
        raise ValueError("Long draft")
    return code


def cached(path, key, compute):
    if path.exists():
        result = json.loads(path.read_bytes())
        if result["key"] != key:
            raise ValueError("Score checkpoint mismatch")
        return result
    return fmt.pilot.save(path, dict(key=key, **compute()))


def grade_edit(original, view, action, ranges, signature, tests, deps, initial):
    status, stage, changed = fmt.apply(original, view, action, ranges)
    outcomes = initial
    if status == "applied":
        try:
            outcomes = panel.score(changed["solution.py"].decode(), signature, tests, deps)
        except INVALID:
            status = "rejected_edit"
    verified = outcomes is not None
    return dict(status=status, stage=stage, outcomes=outcomes,
                complete=status not in ("invalid_call", "truncated"),
                score=dict(consistent=verified, verified_success=verified and all(outcomes)),
                regression=(any(a and not b for a, b in zip(initial, outcomes, strict=True))
                            if verified else None),
                inputs=action["inputs"], outputs=action["outputs"], seconds=action["seconds"])


def task(folder, item, description, tests, deps, model, tok):
    folder.mkdir(parents=True, exist_ok=True)
    signature = item["signature"]
    text, meta = cpu.prompt(tok, description, signature)
    if meta != item["prompt"]:
        raise ValueError("Changed first prompt")
    first = fmt.sample(folder / "first.json", model, tok, text, meta)
    key = digest(json.dumps([item, tests, first], sort_keys=True))

    def initial_score():
        if first["truncated"]:
            return dict(status="truncated")
        try:
            code = draft(first["text"])
            outcomes = panel.score(code, signature, tests, deps)
        except INVALID:
            return dict(status="rejected_draft")
        status = "unverified" if outcomes is None else ("solved" if all(outcomes) else "failed")
        return dict(status=status, outcomes=outcomes)

    initial = cached(folder / "first-score.json", key, initial_score)
    result = dict(id=item["id"], initial=initial, status=initial["status"],
                  first_cost={k: first[k] for k in ("inputs", "outputs", "seconds")})
    if initial["status"] != "failed":
        return result
    code = draft(first["text"])
    files = {"solution.py": code.encode()}
    issue = description + "\n" + signature
    view, texts, prompts = fmt.render(tok, issue, files)
    if view != {"solution.py": code}:
        raise ValueError("Partial draft")
    if any(p["tokens"] > fmt.ROOM for p in prompts.values()):
        return dict(result, status="edit_overflow")
    actions = {a: fmt.sample(folder / (a + ".json"), model, tok, texts[a], prompts[a]) for a in fmt.ARMS}
    records = {}
    for arm, action in actions.items():
        score_key = digest(json.dumps([key, arm, action], sort_keys=True))
        records[arm] = cached(folder / f"{arm}-score.json", score_key,
                              lambda: grade_edit(files, view, action, arm.startswith("range"),
                                                 signature, tests, deps, initial["outcomes"]))
    return dict(result, status="compared", records=records)


def summary(items, results):
    matched = [r["records"] for r in results if r["status"] == "compared"]
    report = fmt.summarize(items, matched)
    report["eligible"] = sum(i["status"] == "verified" for i in items)
    report["drafts"] = dict(Counter(r["status"] for r in results))
    report["first_cost"] = {k: sum(r["first_cost"][k] for r in results)
                            for k in ("inputs", "outputs", "seconds")}
    report["calls"] = len(results) + len(matched) * len(fmt.ARMS)
    report["stages"] = {a: dict(Counter(r[a]["stage"] for r in matched if r[a]["stage"]))
                        for a in fmt.ARMS}
    return report


def main(root, expected, runner):
    if fmt.pilot.digest(__file__) != runner:
        raise ValueError("Runner changed")
    plan = json.loads(checked(root / "verify.json", expected).read_bytes())
    if cpu.runtime() != plan["identity"]:
        raise ValueError("Changed preflight")
    guard, deps, tok = cpu.setup(root)
    rows = panel.rows(root)
    items = plan["items"]
    if guard != plan["guard"] or len(items) != 64 or sum(i["status"] == "verified" for i in items) != 40:
        raise ValueError("Changed cohort or controls")
    for item, raw in zip(items, cpu.prepare(rows, panel.previous_issues(root.parent), tok), strict=True):
        if item["status"] == "verified":
            if item["controls"] != [[True] * 3] * 2 or raw["status"] != "check_reference":
                raise ValueError("Reference did not pass")
            if any(item[k] != raw[k] for k in ("id", "signature", "prompt")):
                raise ValueError("Changed task")
        elif item != raw:
            raise ValueError("Changed exclusion")
    folder = Path(os.environ["MEW_JOB_DIR"]) / "mbpp"
    folder.mkdir(parents=True, exist_ok=True)
    freeze(folder / "context.json", dict(plan=expected, runner=runner))
    if not ready_for_load("inference"):
        raise SystemExit(TEMPFAIL)
    model = fmt.pilot.load_model(root.parent.parent / "Qwen3.5-4B")
    results = []
    for row, item in zip(rows, items, strict=True):
        if item["status"] != "verified":
            continue
        sub = folder / str(item["id"])
        result = task(sub, item, row["text"], row["test_list"], deps, model, tok)
        results.append(fmt.pilot.save(sub / "done.json", result))
        print(len(results), "/", 40, item["id"], result["status"], flush=True)
    print(fmt.pilot.save(folder / "done.json", summary(items, results)), flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve(), *sys.argv[2:])
