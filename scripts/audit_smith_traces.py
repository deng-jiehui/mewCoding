"""Count structural indicators on a fixed SWE-smith training slice. Never run recorded actions."""

import argparse
import hashlib
import json
import re
from pathlib import Path

TRAJECTORIES = "e41ffbd3f9d1571917ac5b9f4d0108ded4799d9776f597a054203467135a5715"
# SWE-smith train at ea6d7173829c7ec8fa16c22055699ff2e9188091, shards below 17 MB.
TRAIN = {
    0: "c9078e71de617fcb1c6e2719b79f09890e93c3e88a61c5ee9cd7bb79850d714d",
    1: "3e8af6d9125bfbc5835386e8f992f054de6cda6f57bf0cb7ac3a038f0e11502e",
    2: "e17367bdd0fc87fe3bede13f64f0f74c79d71a61a90ff4b444b201ab21d50f5a",
    3: "dc8d53b2452eb970fde590546a11f830afee293a7cb8a908ca2c6b93d9a445b4",
    5: "e9e3025562ae112f6fb80d53c83971e8d418b271641481ca8715881c9cb274f1",
    6: "78dba1970cbd3c466466043e83ed1d0505b45e0e3f1cad0234d40cbbce6fedbd",
    7: "27aa219993d814884296b4798a19bbf8ddbf636e3c0b47578cbaa1fb780a74c2",
    9: "74dcce80661ef5bbb700709f05e1b23f5934fbd9fece160201c6aa0a86aa9d61",
    10: "360c6b5b058dd7404c874d5691482a9be86a77e889008a71a51f55eaee6d3086",
}
# Positive list, selected from training metadata before the tool/response screen.
REPOS = frozenset("""
agronholm__typeguard
seatgeek__thefuzz
pudo__dataset
mahmoud__boltons
agronholm__exceptiongroup
luozhouyang__python-string-similarity
google__textfsm
matthewwithanm__python-markdownify
keleshev__schema
jaraco__inflect
andialbrecht__sqlparse
hukkin__tomli
life4__textdistance
seperman__deepdiff
rubik__radon
tox-dev__pipdeptree
tkrajina__gpxpy
arrow-py__arrow
lincolnloop__python-qrcode
cookiecutter__cookiecutter
pallets__markupsafe
pallets__click
alecthomas__voluptuous
""".split())
FIELDS = ("edit", "repeat", "recovered_match", "pytest_pair", "pair_without_test_edit")


def linked_call(action, response):
    """Recognize only adjacent calls. These strings are observations, never trusted scores."""
    if action.get("role") != "assistant":
        return None
    calls = action.get("tool_calls")
    reply = response.get("content")
    if calls:
        if (len(calls) != 1 or response.get("role") != "tool" or not calls[0].get("id")
                or response.get("tool_call_ids") != [calls[0]["id"]]
                or not isinstance(reply, list) or len(reply) != 1 or reply[0].get("type") != "text"):
            return None
        reply = reply[0]["text"]
        fn = calls[0]["function"]
        name = fn["name"]
        try:
            args = json.loads(fn["arguments"])
        except (ValueError, TypeError):
            return None
        if not isinstance(args, dict):
            return None
    else:
        text = action.get("content")
        if (response.get("role") != "user" or not isinstance(text, str)
                or text.count("<function=") != 1 or not text.rstrip().endswith("</function>")):
            return None
        name, _, body = text.split("<function=")[1].partition(">")
        args = {}
        body = body.rstrip().removesuffix("</function>").strip()
        while body:
            key, sep, rest = body.partition(">")
            value, end, body = rest.partition("</parameter>")
            if not sep or not end or not key.startswith("<parameter=") or "<parameter=" in value:
                return None
            field = key.removeprefix("<parameter=")
            if field in args:
                return None
            args[field] = value
            body = body.strip()
    if not isinstance(reply, str) or not reply.startswith("OBSERVATION:\n"):
        return None
    return name, args, reply.removeprefix("OBSERVATION:\n")


def event(action, response):
    call = linked_call(action, response)
    if call is None:
        return None
    name, args, observation = call
    cmd = args.get("command")
    if name == "str_replace_editor" and cmd == "str_replace":
        path = args.get("path")
        if not isinstance(path, str) or not path.endswith(".py") or not args.get("old_str"):
            return None
        if observation.startswith(f"The file {path} has been edited"):
            return "edit", path
        if observation.startswith("No replacement"):
            return "miss", path
    if (name == "bash" and isinstance(cmd, str)
            and re.fullmatch(r"(?:cd [./\w-]+ && )?(?:python3? -m )?pytest(?: [.:/\w=-]+)*", cmd)):
        if re.search(r"\b[1-9]\d* (?:failed|errors?)\b", observation):
            return "fail", cmd
        if re.search(r"\b[1-9]\d* passed\b", observation):
            return "pass", cmd
    return None


def indicators(messages):
    flags = set()
    edits, misses, failed, revised = set(), set(), {}, set()
    for a, b in zip(messages, messages[1:]):
        pair = event(a, b)
        if pair is None:
            continue
        kind, key = pair
        if kind == "miss":
            misses.add(key)
        elif kind == "edit":
            flags.add("edit")
            if key in misses:
                flags.add("recovered_match")
            if key in edits:
                flags.add("repeat")
            revised.update(cmd for cmd, paths in failed.items() if key in paths)
            edits.add(key)
        elif kind == "fail":
            failed[key] = edits.copy()
            revised.discard(key)
        elif kind == "pass":
            if key in revised:
                flags.add("pytest_pair")
            failed.pop(key, None)
            revised.discard(key)
    # A negative filename screen cannot exclude changes through other tools or commands.
    if "pytest_pair" in flags and not any(
            re.search(r"(?:^|/)(?:tests?/|test[^/]*\.py$|[^/]*_test\.py$|conftest\.py$)", p)
            for p in edits):
        flags.add("pair_without_test_edit")
    return flags


def checked(path, expected):
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != expected:
            raise ValueError("Wrong dataset revision")
    return path


def screen(root):
    import pyarrow.parquet as pq

    train = [checked(root/f"train-{i:05d}-of-00011.parquet", h) for i, h in TRAIN.items()]
    tasks = {}
    for row in pq.read_table(train, columns=["instance_id", "repo"]).to_pylist():
        repo = row["repo"].removeprefix("swesmith/")
        slug = repo.rsplit(".", 1)[0]
        if slug in REPOS and row["instance_id"].startswith(repo+"."):
            tasks[row["instance_id"]] = slug
    source = checked(root/"tool-00004-of-00008.parquet", TRAJECTORIES)
    ids = pq.read_table(source, columns=["traj_id"])["traj_id"].to_pylist()
    if not all(ids) or len(set(ids)) != len(ids):
        raise ValueError("Repeated rollout ID")
    data = pq.read_table(source, columns=["instance_id", "resolved", "messages", "traj_id"],
                         filters=[("instance_id", "in", sorted(tasks))]).to_pylist()
    rows = [(x["instance_id"], x["resolved"], indicators(json.loads(x["messages"])), x["traj_id"])
            for x in data]
    return train, tasks, source, rows


def audit(root):
    import pyarrow.parquet as pq

    _, tasks, source, rows = screen(root)
    meta = pq.read_table(source, columns=["instance_id", "resolved"]).to_pylist()
    result = dict(shard_rows=len(meta), shard_tasks=len({r["instance_id"] for r in meta}),
                  shard_resolved=sum(r["resolved"] for r in meta))
    for label, status in (("all", None), ("resolved", True), ("unresolved", False)):
        group = [(i, flags) for i, ok, flags, _ in rows if status is None or ok is status]
        result[label] = dict(rows=len(group), tasks=len({i for i, _ in group}),
                             repos=len({tasks[i] for i, _ in group}),
                             screened_repos=len({tasks[i] for i, f in group if "pair_without_test_edit" in f}),
                             **{k: len({i for i, flags in group if k in flags}) for k in FIELDS})
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    print(json.dumps(audit(parser.parse_args().root), indent=2))
