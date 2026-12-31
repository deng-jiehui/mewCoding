"""Check lossless two-turn representations of recorded edits, without running repository code."""

import argparse
import hashlib
import re
from pathlib import Path

from mewcode.tools.file_tools import _preserve_newlines
from mewcode.training.workspace import FEEDBACK, prompt, step
from scripts.freeze_smith_panel import freeze
from scripts.smith_budget import audit, audit_tokens, call, chain, excerpt, feedback_tail


class Unsupported(ValueError):
    pass


def unique(source, old):
    return bool(old) and source.find(old) >= 0 and source.find(old) == source.rfind(old)


def fold(before, after):
    """Trim a common prefix/suffix and add deterministic context until unique, even for insertions."""
    if before == after or not before:
        raise Unsupported("empty_or_unchanged")
    left = 0
    while left < min(len(before), len(after)) and before[left] == after[left]:
        left += 1
    a, b = len(before), len(after)
    while min(a, b) > left and before[a-1] == after[b-1]:
        a -= 1
        b -= 1
    while not unique(before, before[left:a]):
        if left:
            left -= 1
        if unique(before, before[left:a]):
            break
        if a < len(before):
            a += 1
            b += 1
    return before[left:a], after[left:b]


def compile_leg(files, edits, path):
    if not edits or any(p != path for p, _, _ in edits):
        raise Unsupported("cross_file")
    if (path not in files or not re.fullmatch(r"(?:[a-z0-9_]+/)*[a-z0-9_]+\.py", path)
            or re.search(r"(^|/)(tests?|test_\w+\.py|\w+_test\.py|conftest\.py|setup\.py)($|/)", path)):
        raise Unsupported("ineligible_path")
    before = after = files[path]
    if "\ufffd" in before or "\x00" in before:
        raise Unsupported("lossy_source")
    for _, old, new in edits:
        if old == new or not unique(after, old):
            raise Unsupported("ambiguous_edit")
        after = after.replace(old, new, 1)
    old, new = fold(before, after)
    original = before.encode()
    tool_old, tool_new = (_preserve_newlines(x, original) for x in (old, new))
    if not unique(before, tool_old) or before.replace(tool_old, tool_new, 1).encode() != after.encode():
        raise Unsupported("byte_mismatch")
    return {**files, path: after}, call(path, old, new), old


def check_tool(files, expected, path, view, text, old):
    # Pass a single temporary file to the project's strict read/edit fixture, never a checkout.
    if old not in view.get(path, "") or not old:
        return False
    status, changed = step({path: files[path]}, text)
    if status != "applied" or set(changed) != {path} or {**files, **changed} != expected:
        raise ValueError("Unexpected tool state")
    return True


def contexts(tok, issue, initial, current, previous, status, observation):
    def second(history):
        return prompt(tok, issue, current, False, history, current=True)

    return dict(first=prompt(tok, issue, initial, False), control=second(None),
                H0=second((previous, status)), H1=second((previous, status+"\n"+observation)))


def probe(tok, issue, files, messages):
    edits, pivot, feedback, outside = chain(messages, files)
    path = edits[0][0]
    try:
        current, previous, old1 = compile_leg(files, edits[:pivot], path)
        final, target, old2 = compile_leg(current, edits[pivot:], path)
    except Unsupported as exc:
        return {"unsupported": str(exc)}
    initial = excerpt(issue, files)
    updated = excerpt(issue, current)
    visible = old1 in initial.get(path, "") and old2 in updated.get(path, "")
    verified = (visible and check_tool(files, current, path, initial, previous, old1)
                and check_tool(current, final, path, updated, target, old2))
    hashes = [hashlib.sha256(s[path].encode()).hexdigest() for s in (files, current, final)]
    result = dict(changes=[pivot, len(edits)-pivot], outside_source=outside, state_hashes=hashes,
                  visible=[old1 in initial.get(path, ""), old2 in updated.get(path, "")],
                  strict_tool_verified=verified)
    for label, observation in (("raw", feedback), ("tail", feedback_tail(tok, feedback))):
        if not observation.strip():
            continue
        views = contexts(tok, issue, initial, updated, previous, FEEDBACK["applied"], observation)
        result[label] = audit_tokens(tok, views, previous, target)
    return result


def dev_probe(tok, issue, files):
    # Static no-change stress fixture. Never read development trajectories or evaluator data.
    view = excerpt(issue, files)
    history, feedback = " a"*319, " b"*192
    views = contexts(tok, issue, view, view, history, FEEDBACK["invalid_call"], feedback)
    result = audit_tokens(tok, views, history)
    if result["previous_with_eos"] != 320 or len(tok.encode(feedback, add_special_tokens=False)) != 192:
        raise ValueError("Unexpected stress fixture length")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("train_dir", "tool_dir", "panel_path", "src", "model", "output"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    report = audit(args.train_dir, args.tool_dir, args.panel_path, args.src, args.model,
                   train_probe=probe, dev_probe=dev_probe)
    print(freeze(args.output, report))
