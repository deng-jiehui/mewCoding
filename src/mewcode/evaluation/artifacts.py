"""按实际记录展示完整调用、时间线和版本差异，不改写旧日志。"""

from __future__ import annotations

import difflib
import json
import subprocess
from pathlib import Path


def records(path: Path):
    if not path.is_file():
        return
    with path.open(encoding="utf-8") as stream:
        for index, line in enumerate(stream):
            try:
                if line.strip():
                    value = json.loads(line)
                    if not isinstance(value, dict):
                        raise ValueError("记录必须是 JSON 对象")
                    yield value
            except ValueError:
                yield {
                    "event": "parse_error",
                    "line": index + 1,
                    "message": "该行不完整或不能解析，原始文件仍保留",
                }


def complete_records(path: Path):
    pending = None
    pending_key = None
    parts = []
    for row in records(path):
        if "type" not in row and isinstance(row.get("kind"), str):
            row = {**row, "type": row["kind"]}
        value = row.get("value", {})
        response = row.get("event") == "response"
        kind = value.get("type") if response else row.get("type")
        block_kind = {
            "TextDelta": "TextBlock",
            "ThinkingDelta": "ThinkingBlock",
            "TextOut": "TextBlock",
            "ThinkOut": "ThinkingBlock",
        }.get(kind)
        if block_kind:
            key = (row.get("call"), block_kind, response)
            if pending and pending_key != key:
                target = pending["value"] if pending_key[2] else pending
                target["text"] = "".join(parts)
                yield pending
                pending = None
                parts = []
            if pending is None:
                pending = (
                    {**row, "value": {**value, "type": block_kind}}
                    if response
                    else {**row, "type": block_kind}
                )
                pending_key = key
            parts.append((value if response else row).get("text", ""))
        else:
            if pending:
                target = pending["value"] if pending_key[2] else pending
                target["text"] = "".join(parts)
                yield pending
                pending = None
                parts = []
            yield row
    if pending:
        target = pending["value"] if pending_key[2] else pending
        target["text"] = "".join(parts)
        yield pending


def call_detail(directory: Path, call_id: int) -> dict:
    result = {"call": call_id, "request": None, "responses": [], "end": None}
    for row in complete_records(directory / "requests.jsonl"):
        if row.get("call") != call_id:
            continue
        if row["event"] == "request":
            result["request"] = row
        elif row["event"] == "end":
            result["end"] = row
        else:
            result["responses"].append(row)
    if result["request"] is None:
        raise KeyError(call_id)
    return result


def timeline(directory: Path, *, after=0, limit=50, stream="requests") -> dict:
    if (
        stream not in {"requests", "events", "tools"}
        or after < 0
        or not 1 <= limit <= 200
    ):
        raise ValueError("时间线参数非法")
    path = directory / (stream + ".jsonl")
    selected = []
    has_more = False
    source = (
        tool_records(directory)
        if stream == "tools"
        else complete_records(path)
    )
    for index, row in enumerate(source):
        if index < after:
            continue
        if len(selected) >= limit:
            has_more = True
            break
        selected.append({"sequence": index, "source": "local", "data": row})
    return {
        "rows": selected,
        "next_cursor": after + len(selected),
        "has_more": has_more,
        "available": path.exists() or bool(selected),
        "stream": stream,
    }


def tool_records(directory: Path):
    if (directory / "tools.jsonl").is_file():
        yield from records(directory / "tools.jsonl")
        return
    for row in records(directory / "events.jsonl"):
        kind = row.get("type") or row.get("kind")
        if kind in ("ToolCallStart", "ToolCallEnd"):
            yield {
                "phase": "begin"
                if kind == "ToolCallStart"
                else "finish",
                "source": "legacy_event",
                "call_id": row["id"],
                "name": row["name"],
                "arguments": row.get("input"),
                "result": row.get("result"),
                "at": row.get("at"),
                "elapsed_seconds": None,
                "execution_id": None,
            }


def file_diff(run: dict) -> list[dict]:
    directory = Path(run["directory"])
    exported = directory / "diffs.json"
    if exported.is_file() and not exported.is_symlink():
        try:
            data = json.loads(exported.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        if isinstance(data, list):
            return [
                row for row in data
                if isinstance(row, dict) and isinstance(row.get("path"), str)
                and isinstance(row.get("diff"), str)
            ]
    workspace = directory / "workspace"
    rows = []
    changed = run.get("raw", {}).get("score", {}).get("changed_files", []) if workspace.is_dir() else []
    for name in changed:
        path = (workspace / name).resolve()
        if not path.is_relative_to(workspace.resolve()):
            continue
        commit = run.get("raw", {}).get("initial", {}).get("commit", "HEAD")
        result = subprocess.run(
            ["git", "-C", str(workspace), "show", commit + ":" + name],
            capture_output=True,
            timeout=10,
            check=False,
        )
        before = (
            result.stdout.decode("utf-8", errors="replace")
            if result.returncode == 0
            else ""
        )
        after = (
            path.read_text(encoding="utf-8", errors="replace")
            if path.is_file()
            else ""
        )
        patch = "".join(
            difflib.unified_diff(
                before.splitlines(keepends=True),
                after.splitlines(keepends=True),
                fromfile="a/" + name,
                tofile="b/" + name,
            )
        )
        rows.append(
            {
                "path": name,
                "diff": patch,
                "baseline": commit
                if result.returncode == 0
                else "new_or_unavailable",
            }
        )
    patch = directory / "diff.patch"
    if not rows and patch.is_file() and not patch.is_symlink():
        text = patch.read_text(encoding="utf-8", errors="replace")
        if text.strip():
            return [{"path": "diff.patch", "diff": text, "baseline": run.get("raw", {}).get("revision")}]
    return rows
