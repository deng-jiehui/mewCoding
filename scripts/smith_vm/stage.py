"""Stage only exact source replacements. Never run a recorded command or use a patch column."""
import hashlib
import argparse
import json
from pathlib import Path
import re

from scripts.audit_smith_traces import checked, event, TRAIN, TRAJECTORIES
from build import build, source

PANEL = "2df3d621702c524f2d72863c4cf26e735ea664a90bc5ae5caa9f77ea7b35107d"
CONTROL = "Suor__funcy.207a7810.func_basic__8p9pyy4c"
REVS = (
    "3a4371370edcf9ff75c79c0ea74a82eb8718ed7d",
    "57690b8f8b4ea3fa0ece744d874f1365127a1bd6",
    "01590a28316089e5629e331c81ac2ce3b1e33925",
    "b798b5717fcdf54d2d4ac704209ea09c1307999d",
    "7c99db0cf882ae7063912708fd7f936675fe7842",
    "28086730841d158cc24af3b68a56f7b5504c3124",
    "583d5a69e55458323d04bcb7460e3584bedc8c2f",
)
TARGETS = ("src/exceptiongroup/_catch.py", "src/typeguard/_transformer.py",
           "textdistance/algorithms/phonetic.py", "markdownify/__init__.py",
           "markdownify/__init__.py", "radon/raw.py", "deepdiff/delta.py")


def sha(path):
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def restore(files, reference):
    for name, content in reference.items():
        if name.startswith(("tests/", "radon/tests/")):
            if name in files and files[name] != content:
                raise ValueError("Test mismatch")
            files[name] = content


def replace(text, call):
    fields = re.findall(r"<parameter=(\w+)>(.*?)</parameter>", call, re.S)
    args = dict(fields)
    if len(args) != len(fields) or set(args) != {"command", "path", "old_str", "new_str"}:
        raise ValueError("Ambiguous action")
    old, new = args["old_str"], args["new_str"]
    if not text.count(old) and all(v.startswith("\n") and v.endswith("\n") for v in (old, new)):
        # Some XML messages delimit both multiline arguments by one LF on each side.
        old, new = old[1:-1], new[1:-1]
    if not old or text.count(old) != 1:
        raise ValueError("Edit preimage not unique")
    return text.replace(old, new, 1)


def snapshots(messages, files, target):
    text = files[target].decode()
    failures, matches, changes = {}, [], []
    for index, (action, observation) in enumerate(zip(messages, messages[1:])):
        pair = event(action, observation)
        if not pair:
            continue
        kind, key = pair
        if kind == "edit":
            name = key.removeprefix("/testbed/")
            if name not in files:  # Reproduction helpers are never shipped to the guest.
                continue
            if name != target or key != "/testbed/"+target:
                raise ValueError("Unexpected repository edit")
            text = replace(text, action["content"])
            changes.append(index)
        if kind == "fail" and changes:
            failures[key] = (index, text)
        if kind == "pass" and key in failures:
            step, before = failures.pop(key)
            if changes[-1] > step and before != text:
                matches.append((step, index, before, text))
    if not matches or matches[-1][3] != text:
        raise ValueError("No paired failure followed by final source")
    step, passed, before, final = matches[-1]
    return before.encode(), final.encode(), dict(failure=step, passed=passed, edits=changes)


def prepare(root, panel, selected):
    import pyarrow.parquet as pq

    tasks = json.loads(checked(panel, PANEL).read_text())["candidates"]
    shards = [checked(root/f"train-{i:05d}-of-00011.parquet", s) for i, s in TRAIN.items()]
    ids = [CONTROL]+[t["instance_id"] for t in tasks]
    rows = pq.read_table(shards, columns=["instance_id", "FAIL_TO_PASS", "PASS_TO_PASS"],
                         filters=[("instance_id", "in", ids)]).to_pylist()
    if sorted(x["instance_id"] for x in rows) != sorted(ids):
        raise ValueError("Missing or duplicate test IDs")
    tests = {x["instance_id"]: x for x in rows}
    shard = checked(root/"tool-00004-of-00008.parquet", TRAJECTORIES)
    data = pq.read_table(shard, columns=["instance_id", "traj_id", "messages"],
                         filters=[("traj_id", "in", [x["traj_id"] for x in tasks])]).to_pylist()
    images = Path("images")
    images.mkdir(exist_ok=True)
    plan = {}

    def add(label, group, item, files):
        path = images/(label+".cpio")
        build(path, group, files)
        plan[label] = dict(hash=sha(path), tests=tests[item])

    bad, rev = source("source/bad.tgz")
    good, base = source("source/good.tgz")
    if (rev, base) != ("d4376fb01d4012dc609c40098695524b7d55898d", "207a7810c216c7408596d463d3f429686e83b871"):
        raise ValueError("Unexpected control")
    restore(bad, good)
    add("bad", "ctrl", CONTROL, bad)
    bad["funcy/seqs.py"] = good["funcy/seqs.py"]
    add("good", "ctrl", CONTROL, bad)
    for i, task in enumerate(tasks):
        if i not in selected:
            continue
        slug, prefix = task["repo"].rsplit(".", 1)
        files, revision = source(f"source/{i}.tgz")
        upstream, base = source(f"source/{slug}.tar.gz")
        if not base.startswith(prefix) or revision != REVS[i]:
            raise ValueError("Unexpected source")
        restore(files, upstream)
        if i == 0:
            # The source-only archive lacks flit_scm build metadata. Pin the
            # same local version in all three states without running a build.
            version = "src/exceptiongroup/_version.py"
            if version in files or b'write_to = "src/exceptiongroup/_version.py"' not in files["pyproject.toml"]:
                raise ValueError("Unexpected exceptiongroup build configuration")
            files[version] = b'version = "0+g0b4f4937"\n'

        entry, = [row for row in data if row["instance_id"] == task["instance_id"]
                  and row["traj_id"] == task["traj_id"]]
        target = TARGETS[i]
        prior, final, steps = snapshots(json.loads(entry["messages"]), files, target)
        for stage, content in (("base", files[target]), ("prior", prior), ("final", final)):
            files[target] = content
            key = f"{i}-{stage}"
            add(key, str(i), task["instance_id"], files)
            plan[key].update(rev=revision, test_revision=base, steps=steps)
        print(i, len(steps["edits"]), flush=True)
    with open("plan.json", "x") as f:
        json.dump(plan, f, sort_keys=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("panel", type=Path)
    parser.add_argument("--only", type=int, choices=range(7), nargs="+", default=list(range(7)))
    args = parser.parse_args()
    if Path("plan.json").exists():
        parser.error("Use a new working directory for a new plan")
    prepare(args.root, args.panel, args.only)
