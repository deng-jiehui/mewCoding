"""评测观察记录；保持运行时事件不变，只合并落盘文本。"""

from __future__ import annotations

import json
from pathlib import Path
from time import perf_counter

from scripts.skill_eval_recording import serializable

from .model import utc_now


def append(path: Path, row: dict):
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(row, ensure_ascii=False) + "\n")


class ExecutionRecorder:
    def __init__(self, directory: Path):
        self.directory = directory
        self.started = {}
        self.pending = None
        self.parts = []

    def tool(self, phase, execution):
        if phase == "begin":
            self.started[execution.execution_id] = perf_counter()
        result = serializable(execution.result)
        if result:
            # 原文由已有 EvidenceStore 保存，避免观察器再存一份。
            result.pop("raw_content", None)
        row = {
            "phase": phase,
            "at": utc_now(),
            "execution_id": execution.execution_id,
            "call_id": execution.call_id,
            "name": execution.name,
            "arguments": execution.arguments,
            "cwd": str(execution.context.cwd),
            "started": execution.started,
            "cancelled": execution.cancelled,
            "result": result,
        }
        if phase == "finish":
            row["elapsed_seconds"] = perf_counter() - self.started.pop(
                execution.execution_id,
                perf_counter(),
            )
        append(self.directory / "tools.jsonl", row)

    def event(self, event):
        row = serializable(event)
        if row["type"] == "ToolCallEnd" and row.get("result"):
            row["result"].pop("raw_content", None)
        kind = {"TextOut": "TextBlock", "ThinkOut": "ThinkingBlock"}.get(
            row["type"]
        )
        if kind:
            if self.pending and self.pending["type"] != kind:
                self.flush()
            if self.pending is None:
                self.pending = {"type": kind, "at": utc_now()}
            self.parts.append(row["text"])
        else:
            self.flush()
            append(self.directory / "events.jsonl", {"at": utc_now(), **row})

    def flush(self):
        if self.pending:
            append(
                self.directory / "events.jsonl",
                {
                    **self.pending,
                    "text": "".join(self.parts),
                },
            )
            self.pending = None
            self.parts = []
