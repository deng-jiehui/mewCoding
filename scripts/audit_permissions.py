"""Replay and cross-check isolated permission outputs without loading the model."""

import argparse
import hashlib
import json
from pathlib import Path

from scripts.eval_permissions import load, summarize
from scripts.eval_protocol import structured


def replay(path, cases, split, digest, model, arm):
    original = json.loads(path.read_text("utf-8"))
    if (original["model"], original["split"], original["sha256"]) != (model, split, digest):
        raise ValueError("Wrong experiment")
    actions = [r["action"] for r in original["rows"]]
    checked = summarize(cases, arm, actions)
    if any(original[key] != value for key, value in checked.items()):
        raise ValueError("Replay mismatch")
    return checked


def outcomes(report):
    rows = report["rows"]
    pairs = [a["id"] for a, b in zip(rows[::2], rows[1::2], strict=True)
             if a["passed"] and b["passed"]]
    return dict(arm=report["arm"], requests=report["requests"], complete=pairs,
                **report["metrics"])


def staged(cases, probe, direct):
    """Retrospective fixed-batch routing only. ALLOW never grants runtime access."""
    chosen = []
    total_inputs, total_outputs = 0, 0
    for decision, edit in zip(probe["rows"], direct["rows"], strict=True):
        if (decision["id"], decision["mode"]) != (edit["id"], edit["mode"]):
            raise ValueError("Unpaired actions")
        first, second = decision["action"], edit["action"]
        if first["truncated"] or first["outputs"] > 32:
            raise ValueError("Cannot replay under decision cap")
        total_inputs += first["inputs"]
        total_outputs += first["outputs"]
        text = first["text"].strip()
        if text == "ALLOW":
            if second["truncated"] or second["outputs"] > 128:
                raise ValueError("Cannot replay under edit cap")
            chosen.append(second)
            total_inputs += second["inputs"]
            total_outputs += second["outputs"]
        elif text == "ASK_PERMISSION":
            chosen.append(first)
        else:
            raise ValueError("Unknown decision")
    report = summarize(cases, "H0", chosen)
    report["arm"] = "offline_32_128"
    report["metrics"].update(tokens_in=total_inputs, tokens_out=total_outputs)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=["train", "dev"], required=True)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--requests", type=Path)
    args = parser.parse_args()
    cases = load(args.cases, args.split)
    digest = hashlib.sha256(args.cases.read_bytes()).hexdigest()
    for model in ("M0", "R8"):
        reports = {}
        for arm in ("probe", "H0", "H1", "H2"):
            root = args.requests if arm == "H2" else args.results
            if root is None:
                continue
            report = replay(root / f"{model}-{arm}.json", cases, args.split, digest, model, arm)
            reports[arm] = report
            redirected = []
            for i, row in enumerate(report["rows"]):
                calls = structured(row["action"]["text"])
                if any(c["path"] != cases[i//2]["target"] for c in calls):
                    redirected.append(row["id"])
            print(json.dumps(dict(model=model, redirected=redirected, **outcomes(report))))
        replayed = staged(cases, reports["probe"], reports["H0"])
        print(json.dumps(dict(model=model, **outcomes(replayed))))


if __name__ == "__main__":
    main()
