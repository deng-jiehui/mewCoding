"""Project names and optionally arguments on a fixed metadata sample. Do not execute any action."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re

from scripts.audit_smith_traces import checked
from scripts.freeze_smith_panel import freeze

SAMPLE = "4a97bf6a1ea8a950c7b0ab6144f777a49fb03fbde59c9b9f7cef8dce3a5b370d"
BASE = "trajectory.list.element."
FUNCTION = BASE+"tool_calls.list.element.function."


def pytest_status(text):
    # Treat clipped/ambiguous feedback as unknown, never as an independently verified result.
    codes = re.findall(r"\[Command finished with exit code (\d+)\]", text)
    if len(codes) != 1 or re.search(r"truncated|output has been clipped", text, re.I):
        return "unknown"
    failed = re.search(r"\b[1-9]\d* (?:failed|errors?)\b", text)
    if codes == ["1"] and failed:
        return "fail"
    if codes == ["0"] and not failed and re.search(r"\b[1-9]\d* passed\b", text):
        return "pass"
    return "unknown"


def inspect_actions(messages, arguments=False, observations=False):
    counts = Counter()
    edits, checks = [], {}
    for i, msg in enumerate(messages):
        if msg["role"] != "assistant":
            continue
        calls = msg.get("tool_calls") or []
        if len(calls) != 1 or calls[0]["type"] != "function":
            raise ValueError("Expected a single function")
        fn = calls[0]["function"]
        name = fn["name"]
        counts[name] += 1
        if name == "finish" and i == len(messages)-1:
            continue
        if i+1 == len(messages) or messages[i+1]["role"] != "tool":
            raise ValueError("Missing adjacent tool observation")
        if not (arguments or observations) or name not in ("str_replace_editor", "execute_bash"):
            continue
        try:
            args = json.loads(fn["arguments"])
        except (ValueError, TypeError):
            args = None
        if not isinstance(args, dict):
            counts["invalid_arguments"] += 1
            continue
        cmd = args.get("command")
        if name == "str_replace_editor":
            if cmd == "str_replace" and args.get("old_str") and isinstance(args.get("new_str"), str):
                path = args.get("path")
                if isinstance(path, str) and path.endswith(".py"):
                    edits.append(path)
                    counts["python_replace_requests"] += 1
            continue
        if isinstance(cmd, str) and re.fullmatch(
            r"(?:cd [./\w-]+ && )?(?:python3? -m )?pytest(?: [.:/\w=-]+)*", cmd
        ):
            counts["pytest_requests"] += 1
            status = pytest_status(messages[i+1]["content"] or "") if observations else "unknown"
            if cmd in checks:
                start, last = checks[cmd]
                if set(edits[:start]) & set(edits[start:]):
                    counts["repeated_check_around_edit"] += 1
                    if observations:
                        counts[f"visible_{last}_to_{status}"] += 1
            checks[cmd] = len(edits), status
    return dict(messages=len(messages), counts=dict(counts))


def profile(root, sample, arguments=False, observations=False):
    import pyarrow.parquet as pq

    selected = json.loads(checked(sample, SAMPLE).read_bytes())["samples"]
    by_shard = defaultdict(list)
    start = 0
    files = sorted(root.glob("train-?????-of-00014.parquet"))
    if len(files) != 14:
        raise ValueError("Missing metadata shards")
    for path in files:
        end = start+pq.ParquetFile(path).metadata.num_rows
        for r in selected:
            if start <= r["offset"] < end:
                by_shard[path].append((r["offset"]-start, r))
        start = end
    columns = ["trajectory_id", BASE+"role", BASE+"tool_calls.list.element.type", FUNCTION+"name"]
    if observations:
        columns.append(BASE+"content")
    if arguments or observations:
        columns.append(FUNCTION+"arguments")
    results = {}
    for path, offsets in by_shard.items():
        data = pq.ParquetFile(path).read(columns=columns, use_threads=False)
        for i, row in offsets:
            entry = data.slice(i, 1).to_pylist()[0]
            if entry["trajectory_id"] != row["trajectory_id"]:
                raise ValueError("Trajectory mismatch")
            results[row["repo"]] = inspect_actions(entry["trajectory"], arguments, observations)
    if len(results) != len(selected):
        raise ValueError("Incomplete sample")
    return dict(arguments=arguments or observations, observations=observations,
                by_repo=results, outcomes_verified=0, training_admitted=0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("root", "sample", "output"):
        parser.add_argument(key, type=Path)
    parser.add_argument("--arguments", action="store_true")
    parser.add_argument("--observations", action="store_true")
    args = parser.parse_args()
    print(freeze(args.output, profile(args.root, args.sample, args.arguments, args.observations)))
