"""Pin private replay candidates and an internal development panel without running any tools."""

import argparse
import hashlib
import json
import unicodedata
from pathlib import Path

from scripts.audit_smith_traces import REPOS, TRAIN, TRAJECTORIES, screen

DEV = ("davidhalter__parso", "facelessuser__soupsieve", "lepture__mistune", "martinblech__xmltodict")
QUOTAS = {"func_basic": 2, "combine_file": 1}


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def select_dev(rows):
    if set(DEV) & REPOS:
        raise ValueError("Training repository in development")
    groups = {(repo, family): [] for repo in DEV for family in QUOTAS}
    for row in rows:
        if not (row["problem_statement"] or "").strip():
            continue
        key = row["instance_id"]
        version, _, mutation = key.rpartition(".")
        group = (version.rpartition(".")[0], mutation.partition("__")[0])
        if group in groups:
            groups[group].append(key)
    selected = []
    for group, pool in groups.items():
        n = QUOTAS[group[1]]
        if len(set(pool)) < n:
            raise ValueError(f"Incomplete development stratum {group}")
        selected.extend(sorted(set(pool), key=lambda s: digest("mew-dev-v2:"+s))[:n])
    return selected


def partition(candidates, development, metadata):
    """Do not silently replace a colliding or missing task with another example."""
    keys = [key for key, _ in candidates] + development
    if len(set(keys)) != len(keys) or len(set(t for _, t in candidates)) != len(candidates):
        raise ValueError("Repeated instance or trajectory")
    if len(metadata) != len(keys) or {x["instance_id"] for x in metadata} != set(keys):
        raise ValueError("Missing or duplicate metadata")
    fingerprints = set()
    records = {}
    for row in metadata:
        key = row["instance_id"]
        repo = row["repo"].removeprefix("swesmith/")
        slug = repo.rpartition(".")[0]
        if (not key.startswith(repo+".") or not row["image_name"]
                or slug not in (DEV if key in development else REPOS)):
            raise ValueError("Inconsistent task provenance")
        text = unicodedata.normalize("NFKC", row["problem_statement"] or "").casefold()
        normalized = " ".join(text.split())
        fingerprint = digest(normalized)
        if not normalized or fingerprint in fingerprints:
            raise ValueError("Missing or duplicate issue")
        fingerprints.add(fingerprint)
        records[key] = dict(instance_id=key, repo=repo, image_name=row["image_name"],
                            issue_sha256=fingerprint)
    train = [dict(records[key], traj_id=tid) for key, tid in sorted(candidates)]
    dev = [records[key] for key in development]
    if {r["image_name"] for r in train} & {r["image_name"] for r in dev}:
        raise ValueError("Shared image")
    return dict(candidates=train, development=dev)


def manifest(root):
    import pyarrow.parquet as pq

    shards, _, _, rows = screen(root)
    candidates = [(i, tid) for i, ok, flags, tid in rows if ok and "pair_without_test_edit" in flags]
    if len(candidates) != 7:
        raise ValueError("Unexpected candidate count")
    repos = pq.read_table(shards, columns=["repo"])["repo"].unique().to_pylist()
    dev_repos = [r for r in repos if r.removeprefix("swesmith/").rpartition(".")[0] in DEV]
    pool = pq.read_table(shards, columns=["instance_id", "problem_statement"],
                         filters=[("repo", "in", dev_repos)]).to_pylist()
    dev = select_dev(pool)
    metadata = pq.read_table(shards, columns=["instance_id", "repo", "image_name", "problem_statement"],
                             filters=[("instance_id", "in", dev+[i for i, _ in candidates])]).to_pylist()
    return dict(version=2, status="awaiting_isolated_replay", train_shards=TRAIN,
                trajectory_shard=TRAJECTORIES, **partition(candidates, dev, metadata))


def freeze(path, panel):
    content = json.dumps(panel, sort_keys=True, indent=2)+"\n"
    try:
        with path.open("xb") as out:
            out.write(content.encode())
    except FileExistsError:
        if path.read_bytes() != content.encode():
            raise ValueError("Existing manifest differs, refusing to replace it") from None
    return digest(content)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(freeze(args.output, manifest(args.root)))
