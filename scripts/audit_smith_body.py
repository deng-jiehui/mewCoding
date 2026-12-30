"""Post-hoc, first-turn-only replay. The experimental change never reaches a real file."""

import argparse
import json
from pathlib import Path

from scripts.eval_bfcl_protocol import decode
from scripts.gym_body import TOOL
from scripts.score_smith_feedback import assess
from scripts.smith_feedback import MODELS, apply, load, saved_batch


def unwrap(task, action):
    """Only remove one exact, redundant header on a no-docstring fixture."""
    if action["truncated"] or len(action["text"]) > 4096:
        return action
    calls = decode(action["text"], TOOL)
    if len(calls) != 1:
        return action
    args = calls[0][TOOL["name"]]
    header = task.binding.prefix
    if set(args) != {"body"} or header.count("\n") != 1 or not args["body"].startswith(header):
        return action
    body = args["body"][len(header):]
    lines = body.split("\n")
    if (not body.strip() or "\t" in body or "\r" in body or "def " in body
            or any(line.strip() and not line.startswith("    ") for line in lines)):
        return action
    text = action["text"].replace(args["body"], body, 1)
    candidate = dict(action, text=text)
    # Reapply the original decoder, signature checks and in-memory workspace policy.
    if apply(task, task.original, candidate, "body")[0] != "applied":
        return action
    return candidate


def audit(root, *, numeric=False):
    tasks = load(root, numeric=numeric)
    rows = []
    for model in MODELS:
        actions = saved_batch(root/"predictions", model+"-body-first", tasks)["actions"]
        for task in tasks:
            before = actions[task.name]
            after = unwrap(task, before)
            outcomes = []
            for action in (before, after):
                status, source = apply(task, task.original, action, "body")
                outcomes.append(dict(status=status, **assess(task, source, guards=True)))
            rows.append(dict(model=model, task=task.name, changed=before != after,
                             before=outcomes[0], after=outcomes[1]))
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("strings", type=Path)
    parser.add_argument("numeric", type=Path)
    args = parser.parse_args()
    print(json.dumps(audit(args.strings) + audit(args.numeric, numeric=True), indent=2))
