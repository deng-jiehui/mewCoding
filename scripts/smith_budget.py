"""CPU-only capacity audit. No repository imports, model inference, test execution or training."""

import argparse
import json
import math
import re
from pathlib import Path

from mewcode.training.edits import parse_edit
from mewcode.training.warm_start import encode_completion
from mewcode.training.workspace import FEEDBACK, prompt
from scripts.audit_smith_traces import TRAIN, checked, event, linked_call
from scripts.freeze_smith_panel import freeze
from scripts.smith_admission import PANEL, TOOLS
from scripts.swe_read_probe import ranked_paths, sources, terms

REVIEW = "3d32e64111947944a0eb89c39fc1af71a3d72b45ff11d4c2487a91313949ab5e"
LIMIT = 320
ROOM = 2048 - LIMIT


def excerpt(issue, files):
    visible = {p: body for p, body in files.items()
               if re.fullmatch(r"(?:[a-z0-9_]+/)*[a-z0-9_]+\.py", p)
               and not re.search(r"(^|/)(tests?|examples?(?:\.py)?|docs?|test_\w+\.py|conftest\.py|\w+_test\.py)($|/)", p)}
    if not visible:
        raise ValueError("No eligible source")
    paths, weights = ranked_paths(issue, visible)
    path = paths[0]
    lines = visible[path].splitlines(keepends=True) or [""]

    def score(i):
        return math.fsum(weights.get(t, 0) for t in set(terms(lines[i][:200])))

    center = max(range(len(lines)), key=score)
    start = max(0, min(center-12, len(lines)-24))
    return {path: "".join(lines[start:start+24])}


def render(tok, issue, view, previous, status, observation):
    first = prompt(tok, issue, view, False)
    h0 = prompt(tok, issue, view, False, (previous, status))
    h1 = prompt(tok, issue, view, False, (previous, status+"\n"+observation))
    return {"first": first, "H0": h0, "H1": h1}


def audit_tokens(tok, prompts, previous, target=None):
    lengths = {k: len(tok(v)["input_ids"]) for k, v in prompts.items()}
    first_out = len(tok.encode(previous, add_special_tokens=False)) + 1
    result = dict(inputs=lengths, previous_with_eos=first_out,
                  overflow=[k for k, n in lengths.items() if n > ROOM])
    if first_out > LIMIT:
        result["overflow"].append("previous")
    if target is None:
        return result
    completion = tok.encode(target, add_special_tokens=False)
    if tok.eos_token_id in completion or not completion:
        raise ValueError("Invalid target")
    expected = completion + [tok.eos_token_id]
    result.update(target_with_eos=len(expected), masks_checked=False)
    if len(expected) > LIMIT:
        result["overflow"].append("target")
    if not result["overflow"]:
        for arm in ("control", "H1"):
            ids, labels = encode_completion(tok, prompts[arm], target, LIMIT)
            prefix = tok(prompts[arm])["input_ids"]
            if ids != prefix+expected or labels != [-100]*len(prefix)+expected:
                raise ValueError("Training and generation tokenization or mask mismatch")
        result["masks_checked"] = True
    return result


def feedback_tail(tok, text):
    # Diagnostic only. Keep complete lines without consulting test IDs or expected results.
    tail = ""
    for line in reversed(text.splitlines(keepends=True)):
        if len(tok.encode(line+tail, add_special_tokens=False)) > 192:
            break
        tail = line+tail
    return tail


def call(path, old, new):
    args = dict(path=path, old_string=old, new_string=new)
    body = "".join(f"<parameter={k}>\n{v}\n</parameter>\n" for k, v in args.items())
    text = "<tool_call>\n<function=edit_file>\n"+body+"</function>\n</tool_call>"
    if parse_edit(text) != args:
        raise ValueError("Non-roundtripping edit")
    return text


def chain(messages, files):
    """Find the final candidate correction chain. Never run or trust the logged shell commands."""
    edits, failures, match, outside = [], {}, None, 0
    for a, b in zip(messages, messages[1:]):
        e = event(a, b)
        if not e:
            continue
        kind, key = e
        if kind == "edit":
            path = key.removeprefix("/testbed/")
            if path not in files:
                outside += 1
                continue  # Helpers outside the source snapshot are never staged.
            _, args, _ = linked_call(a, b)
            if key != "/testbed/"+path or not isinstance(args.get("new_str"), str):
                raise ValueError("Unsupported edit")
            edits.append((path, args["old_str"], args["new_str"]))
        elif kind == "fail":
            failures[key] = len(edits), linked_call(a, b)[2]
            match = None
        elif kind == "pass" and key in failures:
            before, observation = failures.pop(key)
            if 0 < before < len(edits):
                match = (before, len(edits), observation)
    if match is None or match[1] != len(edits):
        raise ValueError("Unmatched final state")
    return edits, match[0], match[2], outside


def pair(messages, files):
    edits, before, observation, _ = chain(messages, files)
    if len(edits) - before != 1:
        raise ValueError("Multiple target edits")
    return edits, observation


def replay(state, edit):
    path, old, new = edit
    if old == new or not old or state[path].count(old) != 1:
        raise ValueError("Ambiguous source edit")
    return {**state, path: state[path].replace(old, new, 1)}


def training(tok, issue, files, messages):
    edits, observation = pair(messages, files)
    for edit in edits[:-2]:
        files = replay(files, edit)
    prior, target = edits[-2:]
    current = replay(files, prior)
    replay(current, target)
    view, updated = excerpt(issue, files), excerpt(issue, current)
    previous = call(*prior)
    prompts = render(tok, issue, view, previous, FEEDBACK["applied"], observation)
    prompts["control"] = prompt(tok, issue, updated, False)
    result = audit_tokens(tok, prompts, previous, call(*target))
    result["prior_visible"] = prior[1] in view.get(prior[0], "")
    result["target_visible"] = target[1] in updated.get(target[0], "")
    tail = feedback_tail(tok, observation)
    if tail.strip():
        short = render(tok, issue, view, previous, FEEDBACK["applied"], tail)
        short["control"] = prompts["control"]
        result["tail_probe"] = audit_tokens(tok, short, previous, call(*target))
    return result


def development(tok, issue, files):
    previous = "invalid call"
    prompts = render(tok, issue, excerpt(issue, files), previous, FEEDBACK["invalid_call"],
                     "pytest: 1 failed")
    result = audit_tokens(tok, prompts, previous)
    action, observation = " a"*319, " b"*192
    if any(len(tok.encode(s, add_special_tokens=False)) != n
           for s, n in [(action, 319), (observation, 192)]):
        raise ValueError("Unexpected synthetic payload length")
    stress = render(tok, issue, excerpt(issue, files), action, FEEDBACK["applied"], observation)
    result["stress"] = audit_tokens(tok, stress, action)
    return result


def audit(train_dir, tool_dir, panel_path, src, model, *, train_probe=training, dev_probe=development):
    import pyarrow.parquet as pq
    from transformers import AutoTokenizer

    panel = json.loads(checked(panel_path, PANEL).read_bytes())
    queue = json.loads(checked(tool_dir/"review.json", REVIEW).read_bytes())
    pending = [r for r in queue["records"] if r["status"] == "awaiting_review"]
    cases = {f"t{i}": r for i, r in enumerate(pending)}
    cases.update({f"d{i}": r for i, r in enumerate(panel["development"])})
    pins = json.loads(checked(Path(__file__).with_name("smith_budget_sources.json"),
                              "9693c6c1fe22de91c15e044eacb89577803b441a6f270380c5a1850d7d282fb2").read_bytes())
    if set(cases) != set(pins):
        raise ValueError("Missing task or snapshot")
    train = [checked(train_dir/f"train-{i:05d}-of-00011.parquet", h) for i, h in TRAIN.items()]
    ids = [r["instance_id"] for r in cases.values()]
    rows = pq.read_table(train, columns=["instance_id", "problem_statement"],
                         filters=[("instance_id", "in", ids)]).to_pylist()
    if sorted(r["instance_id"] for r in rows) != sorted(ids):
        raise ValueError("Missing or repeated issue")
    issues = {r["instance_id"]: r["problem_statement"] for r in rows}
    messages = {}
    for i, h in enumerate(TOOLS):
        selected = {r["traj_id"]: r["instance_id"] for r in pending if r["shard"] == i}
        if not selected:
            continue
        path = checked(tool_dir/f"tool-{i:05d}-of-00008.parquet", h)
        data = pq.read_table(path, columns=["instance_id", "traj_id", "messages"],
                             filters=[("traj_id", "in", list(selected))], use_threads=False)
        for r in data.to_pylist():
            key = r["traj_id"]
            if key in messages or selected[key] != r["instance_id"]:
                raise ValueError("Inconsistent trajectory")
            messages[key] = json.loads(r["messages"])
    for file, sha in {
        "tokenizer.json": "5f9e4d4901a92b997e463c1f46055088b6cca5ca61a6522d1b9f64c4bb81cb42",
        "tokenizer_config.json": "316230d6a809701f4db5ea8f8fc862bc3a6f3229c937c174e674ff3ca0a64ac8",
        "chat_template.jinja": "a4aee8afcf2e0711942cf848899be66016f8d14a889ff9ede07bca099c28f715",
    }.items():
        checked(model/file, sha)
    tok = AutoTokenizer.from_pretrained(model, local_files_only=True, trust_remote_code=False)
    results = {}
    for label, r in cases.items():
        rev, archive_sha, _ = pins[label]
        files = sources(checked(src/f"{label}.tgz", archive_sha), rev)
        issue = issues[r["instance_id"]]
        if label.startswith("d"):
            results[label] = dev_probe(tok, issue, files)
        else:
            try:
                results[label] = train_probe(tok, issue, files, messages[r["traj_id"]])
            except ValueError as exc:
                if str(exc) not in {"Unmatched final state", "Unsupported edit", "Multiple target edits",
                                    "Ambiguous source edit", "Non-roundtripping edit"}:
                    raise
                results[label] = {"unsupported": str(exc)}
    return dict(review_sha256=REVIEW, eos=tok.eos_token_id, results=results, training_admitted=0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("train_dir", "tool_dir", "panel_path", "src", "model", "output"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    print(freeze(args.output, audit(args.train_dir, args.tool_dir, args.panel_path, args.src, args.model)))
