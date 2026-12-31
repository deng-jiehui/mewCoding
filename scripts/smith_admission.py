"""Freeze a private, non-executable review queue. Static evidence never admits a training task."""

import argparse
import json
import unicodedata
from collections import Counter
from pathlib import Path

from scripts.audit_smith_traces import REPOS, TRAIN, checked, event, indicators, linked_call
from scripts.freeze_smith_panel import DEV, digest, freeze

PANEL = "2df3d621702c524f2d72863c4cf26e735ea664a90bc5ae5caa9f77ea7b35107d"
REVISION = "08e109b4a59eaeebf80e4675cd125d42e7ac99a4"
TOOLS = (
    "ac76e9efe75978f83d4daec98a55604587dd58b0f1509364893b8778cbf5b487",
    "2d3a4fcdb89bf4ec4485a1abc41d92645a446d115705cbe882dd5fe148afec3a",
    "13a95587cfc2fac8e2d6130b25167c02362add1cf969888574328a49dc8ad319",
    "677831f640fb14e5b7bc02fd2aa729c05cd2068750777eaf877084de03157594",
)


def slug(repo):
    return repo.rsplit(".", 1)[0]


def eligible(panel):
    excluded = panel["candidates"] + panel["development"]
    return REPOS.difference(DEV, (slug(r["repo"]) for r in excluded))


def metadata(rows, panel):
    allowed = eligible(panel)
    excluded = panel["candidates"] + panel["development"]
    images = {r["image_name"] for r in excluded}
    issues = {r["issue_sha256"] for r in excluded}
    tasks = {}
    for row in rows:
        repo = row["repo"].removeprefix("swesmith/")
        key = row["instance_id"]
        if slug(repo) not in allowed:
            continue
        if key in tasks or not key.startswith(repo+".") or not row["image_name"]:
            raise ValueError("Ambiguous training metadata")
        text = unicodedata.normalize("NFKC", row["problem_statement"] or "").casefold()
        issue = " ".join(text.split())
        if not issue or digest(issue) in issues or row["image_name"] in images:
            continue
        tasks[key] = dict(instance_id=key, repo=repo, image_name=row["image_name"],
                          issue_sha256=digest(issue))
    return tasks


def edit_hashes(messages):
    """Conservative overlap check. A reviewer must still verify exact source provenance."""
    hashes = set()
    for a, b in zip(messages, messages[1:]):
        pair = event(a, b)
        if pair and pair[0] == "edit":
            _, args, _ = linked_call(a, b)
            values = [args.get(k) for k in ("old_str", "new_str")]
            if not all(isinstance(v, str) for v in values):
                return []
            old, new = (" ".join(v.split()) for v in values)
            if old and old != new:
                hashes.add(digest(json.dumps([old, new])))
    return sorted(hashes)


def queue(matches, panel):
    seen_tasks, seen_issues = set(), set()
    seen_edits = {h for r in panel["candidates"] for h in r.get("edit_sha256", ())}
    seen_ids = {r["traj_id"] for r in panel["candidates"]}
    counts = Counter()
    records = []
    for row in sorted(matches, key=lambda r: (r["repo"], r["instance_id"], r["shard"], r["traj_id"])):
        repo = slug(row["repo"])
        if repo not in eligible(panel) or not row["instance_id"].startswith(row["repo"]+"."):
            raise ValueError("Out-of-scope task")
        key = (repo, row["instance_id"][len(row["repo"])+1:])
        edits = row["edit_sha256"]
        status = "awaiting_review"
        if not edits:
            status = "ambiguous_edit"
        elif row["traj_id"] in seen_ids or key in seen_tasks:
            status = "duplicate_task_or_trace"
        elif row["issue_sha256"] in seen_issues or seen_edits.intersection(edits):
            status = "duplicate_issue_or_edit"
        else:
            seen_tasks.add(key)
            seen_ids.add(row["traj_id"])
            seen_issues.add(row["issue_sha256"])
            seen_edits.update(edits)
            counts[repo] += 1
        records.append(dict(row, status=status))
    return dict(records=records, pending_by_repo=dict(counts),
                max_after_repo_cap=sum(min(3, n) for n in counts.values()),
                independently_verified=0, training_admitted=0)


PREVIOUS = "3d32e64111947944a0eb89c39fc1af71a3d72b45ff11d4c2487a91313949ab5e"
NEXT_TOOLS = {
    5: "487a3a6bc8d00c4d2e6ace23da10a82c03349ada8b0f6758d5abf8c7f7fa61d4",
    6: "c20d2fc45e67af5d5c6d4c91ca7dfeac69cbaf40442bc2bfe7bac528a99e4b59",
    7: "29b684a990ec25345e9c7ade1b8287a6e41fa7fbabd4734f45420ed29280c868",
}


def coverage(sources, tasks, ledger):
    """Count rows and unique IDs separately. Read no code or tool messages."""
    import pyarrow.parquet as pq

    counts = Counter(slug(r["repo"]) for r in ledger["records"] if r["status"] == "awaiting_review")
    cap = sum(min(3, n) for n in counts.values())
    if dict(counts) != ledger["pending_by_repo"] or cap != ledger["max_after_repo_cap"]:
        raise ValueError("Inconsistent repository cap")
    seen, per_shard = set(), {}
    for shard, path in sources.items():
        table = pq.read_table(path, columns=["instance_id", "resolved"])
        matched = [r for r in table.to_pylist() if r["instance_id"] in tasks]
        ids = [r["instance_id"] for r in matched if r["resolved"] is True]
        if len(ids) != ledger["screened_by_shard"][shard]:
            raise ValueError("Inconsistent screened count")
        seen.update(ids)
        per_shard[shard] = dict(rows=len(table), matched=len(matched), screened=len(ids),
                                distinct=len(set(ids)), structural=sum(
                                    r["shard"] == shard for r in ledger["records"]))
    return dict(per_shard=per_shard, distinct_screened=len(seen),
                screened_repos=len({slug(tasks[k]["repo"]) for k in seen}),
                pending=sum(counts.values()), pending_repos=len(counts),
                max_after_repo_cap=cap, stop_before_replay=cap < 12 or len(counts) < 4)


def build(train_dir, tool_dir, panel_path, *, previous=None, coverage_path=None):
    import pyarrow.parquet as pq

    panel = json.loads(checked(panel_path, PANEL).read_bytes())
    hashes = dict(enumerate(TOOLS))
    if previous is not None:
        # Block entire prior candidate repositories (including rejected rows) before decoding.
        prior = json.loads(checked(previous, PREVIOUS).read_bytes())
        panel["candidates"].extend(prior["records"])
        hashes = NEXT_TOOLS
    train = [checked(train_dir/f"train-{i:05d}-of-00011.parquet", sha) for i, sha in TRAIN.items()]
    sources = {i: checked(tool_dir/f"tool-{i:05d}-of-00008.parquet", sha) for i, sha in hashes.items()}
    repos = pq.read_table(train, columns=["repo"])["repo"].unique().to_pylist()
    allow = [r for r in repos if slug(r.removeprefix("swesmith/")) in eligible(panel)]
    tasks = metadata(pq.read_table(train, columns=["instance_id", "repo", "image_name", "problem_statement"],
                                   filters=[("repo", "in", allow)]).to_pylist(), panel)
    matches, screened = [], []
    for shard, path in sources.items():
        rows = pq.read_table(path, columns=["instance_id", "traj_id", "messages"],
                             filters=[("instance_id", "in", sorted(tasks)), ("resolved", "=", True)],
                             use_threads=False)
        screened.append(len(rows))
        for row in rows.to_pylist():
            messages = json.loads(row["messages"])
            if "pair_without_test_edit" not in indicators(messages):
                continue
            if not row["traj_id"]:
                raise ValueError("Missing trajectory ID")
            matches.append(dict(tasks[row["instance_id"]], shard=shard, traj_id=row["traj_id"],
                                edit_sha256=edit_hashes(messages)))
    ledger = dict(panel_sha256=PANEL, train_shards=TRAIN, trajectory_revision=REVISION,
                  tool_shards=TOOLS, screened_by_shard=screened, **queue(matches, panel))
    if previous is not None:
        ledger.update(previous_sha256=PREVIOUS, tool_shards=hashes,
                      screened_by_shard=dict(zip(hashes, screened, strict=True)))
    if coverage_path is not None:
        freeze(coverage_path, coverage(sources, tasks, ledger))
    return ledger


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("train_dir", "tool_dir", "panel_path", "output"):
        parser.add_argument(key, type=Path)
    parser.add_argument("--previous", type=Path, help="Pinned 00-03 ledger, selects independent 05-07")
    parser.add_argument("--coverage", type=Path, help="Separate static counts, never an admission decision")
    args = parser.parse_args()
    if args.coverage is not None and args.coverage.resolve() == args.output.resolve():
        parser.error("Use separate coverage and ledger paths")
    ledger = build(args.train_dir, args.tool_dir, args.panel_path, previous=args.previous,
                   coverage_path=args.coverage)
    print(freeze(args.output, ledger))
