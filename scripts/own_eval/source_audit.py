"""041. Count training-source capacity without loading patches or running issue text."""
import argparse
import ast
from collections import Counter
import json
from pathlib import Path
import re
import warnings

from scripts.audit_smith_traces import TRAIN, checked
from scripts.freeze_smith_panel import freeze
from scripts.gym_read_probe import TRAIN as GYM
from scripts.own_eval import mbpp_panel, paired_panel, retry_panel, rewrite_panel
from scripts.own_repair_preflight import alias, issue_hash

REBENCH = "0e0bf9355f892ad74ae98d4e1c404f39fd6654a8e351ee3e6ab162e4a64cd3ad"
REBENCH_SIZE = 428839266
PARTIAL = "6c445572667aa9757a15a52aa83691e0152bd6062e69ec6e243a8872eb8b48b9"
PROTOCOL = "36df11c92cc85117d6495501c7d7812dcac288e1b6a39e6a537b5ab1b5ba08ec"
F2P, P2P = "FAIL_TO_PASS", "PASS_TO_PASS"


def example(text):
    """Only a structural indicator. Never compile or execute a probe."""
    lines = text.splitlines()
    for i, raw in enumerate(lines):
        line = raw.strip()
        if len(line) > 512:
            continue
        try:
            if line.startswith("assert "):
                stmt, = ast.parse(line).body
                if not isinstance(stmt, ast.Assert) or stmt.msg or not isinstance(stmt.test, ast.Compare):
                    continue
                op, = stmt.test.ops
                if not isinstance(op, ast.Eq):
                    continue
                call = stmt.test.left
                result = stmt.test.comparators[0]
            elif line.startswith(">>> ") and i+1 < len(lines) and len(lines[i+1]) <= 512:
                call = ast.parse(line[4:], mode="eval").body
                result = ast.parse(lines[i+1].strip(), mode="eval").body
            else:
                continue
            if (not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name)
                    or call.keywords or not call.args):
                continue
            for node in (*call.args, result):
                ast.literal_eval(node)
            return True
        except (ValueError, TypeError, SyntaxError, RecursionError, OverflowError):
            continue
    return False


def metadata(path, columns, counts):
    """Reduce list columns to lengths in Arrow, never export their contents."""
    import pyarrow.parquet as pq
    import pyarrow.compute as pc

    top_level = list(dict.fromkeys(c.split(".")[0] for c in columns))
    for batch in pq.ParquetFile(path).iter_batches(batch_size=128, columns=columns + counts,
                                                   use_threads=False):
        lengths = {k: pc.list_value_length(batch.column(k)).to_pylist() for k in counts}
        for i, row in enumerate(batch.select(top_level).to_pylist()):
            yield dict(row, **{k: v[i] or 0 for k, v in lengths.items()})


def summarize(groups):
    return {step: dict(rows=sum(freq.values()), repos=len(freq),
                       cap=sum(min(3, n) for n in freq.values())) for step, freq in groups.items()}


def audit(rows, kind, blocked, history):
    stages = ["total", "python", "identity", "unused", "unique", "both_lists", "public_example"]
    if kind == "v2":
        stages.append("python312_pytest")
    groups = {k: Counter() for k in stages}
    seen, issues = set(), set(history)
    for row in sorted(rows, key=lambda r: r["instance_id"] or ""):
        name = row["repo"] or ""
        if kind == "smith":
            name = name.removeprefix("swesmith/").rsplit(".", 1)[0].replace("__", "/")
        groups["total"][name] += 1
        if (row.get("language", "python") or "").lower() != "python":
            continue
        groups["python"][name] += 1
        key = row["instance_id"]
        issue = row["problem_statement"] or ""
        valid = (row.get("image_name") if kind == "smith" else
                 re.fullmatch("[0-9a-f]{40}", row["base_commit"] or ""))
        if not (key and name and valid and issue.strip()):
            continue
        groups["identity"][name] += 1
        if alias(name) in blocked:
            continue
        groups["unused"][name] += 1
        h = issue_hash(issue)
        if h in issues or key in seen:
            continue
        issues.add(h)
        seen.add(key)
        groups["unique"][name] += 1
        if not row[F2P] or not row[P2P]:
            continue
        groups["both_lists"][name] += 1
        if not example(issue):
            continue
        groups["public_example"][name] += 1
        if kind == "v2":
            cfg = row["install_config"] or {}
            version = (cfg.get("docker_specs") or {}).get("python_version") or ""
            if (re.fullmatch(r"3\.12(?:\.\d+)?", version)
                    and re.search(r"\bpytest\b", cfg.get("test_cmd") or "")):
                groups["python312_pytest"][name] += 1
    return summarize(groups)


def functions(runs):
    path = checked(runs / "qwen35-036/train.parquet", mbpp_panel.TRAIN)
    used = set()
    for n, sha, ids in (("036", mbpp_panel.IDS, mbpp_panel.task_ids()),
                        ("037", retry_panel.IDS, retry_panel.ids()),
                        ("038", rewrite_panel.IDS, rewrite_panel.ids())):
        if json.loads(checked(runs / f"qwen35-{n}/ids.json", sha).read_bytes()) != ids or used.intersection(ids):
            raise ValueError("Changed or overlapping IDs")
        used.update(ids)
    rows = list(metadata(path, ["task_id"], ["test_list", "challenge_test_list"]))
    if sorted(row["task_id"] for row in rows) != list(range(601, 975)):
        raise ValueError("Wrong train partition")
    return dict(rows=len(rows), unused=len(rows)-len(used), basic3=sum(r["test_list"] == 3 for r in rows),
                challenge=sum(r["challenge_test_list"] > 0 for r in rows))


def screen(root, *, resume_v2=False):
    checked(Path(__file__).resolve().parents[2] / "docs/source-audit-041.md", PROTOCOL)
    runs = root.parent
    blocked = paired_panel.prior_aliases(runs)
    blocked.update(alias(p["repo"]) for p in paired_panel.pins_for(runs))
    history = mbpp_panel.previous_issues(runs)
    jobs = []
    if resume_v2:
        report = json.loads(checked(root / "audit-partial.json", PARTIAL).read_bytes())
        if report["protocol"] != PROTOCOL or report["v2"] != {"status": "missing_verified_file"}:
            raise ValueError("Unexpected partial audit")
    else:
        shards = [checked(runs / f"qwen35-022/train-{i:05d}-of-00011.parquet", h) for i, h in TRAIN.items()]
        gym = checked(runs / "qwen35-017/train.parquet", GYM)
        jobs.extend([("gym", [gym], ["base_commit"]), ("smith", shards, ["image_name"])])
        report = dict(protocol=PROTOCOL, mbpp=functions(runs))
    shared = ["instance_id", "repo", "problem_statement"]
    path = root / "train.parquet"
    if resume_v2 or path.exists():
        if path.stat().st_size != REBENCH_SIZE:
            raise ValueError("Wrong V2 file size")
        config = ["language", "install_config.docker_specs.python_version", "install_config.test_cmd"]
        jobs.append(("v2", [checked(path, REBENCH)], ["base_commit", *config]))
    else:
        report["v2"] = dict(status="missing_verified_file")
    for kind, paths, extra in jobs:
        rows = (r for p in paths for r in metadata(p, shared+extra, [F2P, P2P]))
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            report[kind] = audit(rows, kind, blocked, history)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--resume-v2", action="store_true", help="Reuse verified 041 counts and scan only V2")
    args = parser.parse_args()
    folder = args.root.resolve()
    result = screen(folder, resume_v2=args.resume_v2)
    print(json.dumps(result, sort_keys=True))
    name = "audit-partial.json" if "status" in result["v2"] else "audit.json"
    print(freeze(folder / name, result))
