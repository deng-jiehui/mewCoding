"""将已有执行同步到本地 Opik；本地评价始终是权威来源。"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from uuid import UUID, uuid4

import httpx

from .artifacts import call_detail, records, tool_records
from .model import utc_now

_SYNC_LOCK = threading.Lock()


def remote_id() -> str:
    """Opik 要求 UUIDv7；先持久化 ID，失败重试仍复用同一对象。"""
    value = bytearray(uuid4().bytes)
    value[:6] = int(datetime.now(timezone.utc).timestamp() * 1000).to_bytes(
        6, "big"
    )
    value[6] = 0x70 | (value[6] & 0x0F)
    value[8] = 0x80 | (value[8] & 0x3F)
    return str(UUID(bytes=bytes(value)))


def plain(value):
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    return value


def stream_rows(chunks):
    # 官方接口返回 JSONL 字节流；网络块不保证与行边界一致。
    pending = b""
    for chunk in chunks:
        pending += chunk if isinstance(chunk, bytes) else chunk.encode()
        while b"\n" in pending:
            line, pending = pending.split(b"\n", 1)
            if line.strip():
                yield json.loads(line)
    if pending.strip():
        yield json.loads(pending)


class OpikAdapter:
    def __init__(self, service, *, client=None):
        self.service = service
        self.url = os.environ.get(
            "MEWCODE_OPIK_URL", "http://127.0.0.1:5173/api"
        ).rstrip("/")
        self.project = os.environ.get("MEWCODE_OPIK_PROJECT", "mewcode")
        self._client = client

    @property
    def client(self):
        if self._client is None:
            from opik import Opik

            self._client = Opik(
                host=self.url,
                project_name=self.project,
                batching=False,
                _show_misconfiguration_message=False,
            )
        return self._client

    def status(self) -> dict:
        try:
            response = httpx.get(
                self.url + "/is-alive/ping", timeout=3, trust_env=False
            )
            response.raise_for_status()
            return {
                "available": True,
                "url": self.url,
                "project": self.project,
                "sdk_version": self.sdk_version(),
            }
        except Exception as exc:
            return {"available": False, "url": self.url, "error": str(exc)}

    @staticmethod
    def sdk_version():
        try:
            return version("opik")
        except PackageNotFoundError:
            return "not_installed"

    def sync(self, batch_id: str) -> dict:
        with _SYNC_LOCK:
            batch = self.service.store.batch(batch_id)
            if batch["status"] in {"planned", "running"}:
                raise ValueError("请在批次结束后同步，避免上传未完成结果")
            try:
                return self._sync(batch)
            except Exception as exc:
                # 失败不会改写成绩，已分配的对象 ID 仍保留。
                batch = self.service.store.batch(batch_id)
                batch.setdefault("sync", {}).update(
                    status="error",
                    error=f"{type(exc).__name__}: {exc}",
                    at=utc_now(),
                )
                self.service.store.update_batch(batch)
                return batch["sync"]

    def _sync(self, batch):
        if self._client is None and not self.status()["available"]:
            raise ConnectionError("本地 Opik 尚未就绪；本地记录与成绩已保留")
        store = self.service.store
        runs = [
            self.service.result(r["run_id"])
            for r in store.runs(batch["batch_id"])
        ]
        cases = {
            r["case_id"]
            + ":"
            + str(
                r["raw"].get("case_sha256", r.get("case_sha256", "unknown"))
            ): r
            for r in runs
        }
        revision = hashlib.sha256(
            "\n".join(sorted(cases)).encode()
        ).hexdigest()[:16]
        sync = batch.setdefault("sync", {})
        sync.setdefault("dataset_name", "mewcode-" + revision)
        sync.setdefault("experiments", {})
        sync.update(
            status="syncing",
            at=utc_now(),
            url=self.url,
            project=self.project,
            sdk_version=self.sdk_version(),
        )
        store.update_batch(batch)
        dataset = self.client.get_or_create_dataset(
            name=sync["dataset_name"],
            project_name=self.project,
        )
        sync["dataset_id"] = dataset.id
        items = {
            item["case_key"]: item
            for item in dataset.get_items()
            if "case_key" in item
        }
        missing = [key for key in cases if key not in items]
        if missing:
            dataset.insert(
                [
                    {
                        "case_key": key,
                        "case_id": cases[key]["case_id"],
                        "case_sha256": key.split(":", 1)[1],
                        "prompt": next(
                            (
                                c["prompt"]
                                for c in batch.get("cases", [])
                                if c["case_id"] == cases[key]["case_id"]
                            ),
                            cases[key].get("task", {}).get("prompt")
                            or "历史任务要求未记录",
                        ),
                    }
                    for key in missing
                ]
            )
            items = {
                item["case_key"]: item
                for item in dataset.get_items()
                if "case_key" in item
            }
        for run in runs:
            if run["assessment"] is None:
                continue
            variant = run["variant"]
            experiment = sync["experiments"].setdefault(
                variant,
                {
                    "id": remote_id(),
                    "name": batch["batch_id"] + "--" + variant,
                },
            )
            store.update_batch(batch)
            if not experiment.get("created"):
                # ID 已写入后才发创建请求，重试可幂等创建同一实验。
                self.client.create_experiment(
                    dataset_name=sync["dataset_name"],
                    name=experiment["name"],
                    project_name=self.project,
                    experiment_id=experiment["id"],
                    experiment_config={
                        "batch_id": batch["batch_id"],
                        "variant": variant,
                        "scorer_version": run["assessment"]["scorer_version"],
                    },
                )
                experiment["created"] = True
                store.update_batch(batch)
            current = store.run(run["run_id"])
            mapping = current.setdefault(
                "opik",
                {
                    "trace_id": remote_id(),
                    "item_id": remote_id(),
                    "span_ids": {},
                    "tools": {},
                },
            )
            key = (
                run["case_id"]
                + ":"
                + str(
                    run["raw"].get(
                        "case_sha256", run.get("case_sha256", "unknown")
                    )
                )
            )
            mapping.update(
                experiment_id=experiment["id"],
                dataset_id=dataset.id,
                dataset_item_id=items[key]["id"],
                url=self.url,
            )
            store.update_run(current)
            assessment = run["assessment"]
            if (
                mapping.get("assessment_revision") != assessment["revision"]
                or mapping.get("schema_version") != "mewcode-opik-v1"
            ):
                self._trace(run, mapping)
                mapping["assessment_revision"] = assessment["revision"]
                mapping["schema_version"] = "mewcode-opik-v1"
                store.update_run(current)
            if not mapping.get("linked"):
                self.client.rest_client.experiments.create_experiment_items(
                    experiment_items=[
                        {
                            "id": mapping["item_id"],
                            "experiment_id": experiment["id"],
                            "dataset_item_id": items[key]["id"],
                            "trace_id": mapping["trace_id"],
                            "project_name": self.project,
                        },
                    ]
                )
                mapping["linked"] = True
                store.update_run(current)
        if self.client.flush(timeout=30) is False:
            raise RuntimeError("Opik 未在限时内完成上传")
        sync.update(status="synced", at=utc_now(), error=None)
        store.update_batch(batch)
        return sync

    def _trace(self, run, mapping):
        directory = Path(run["directory"])
        raw, assessment = run["raw"], run["assessment"]
        scores = []
        if assessment["status"] in {"passed", "failed"}:
            scores.append(
                {
                    "name": f"solved.r{assessment['revision']}",
                    "value": int(assessment["status"] == "passed"),
                    "reason": assessment["reason"],
                }
            )
        for check in raw.get("score", {}).get("checks", []):
            if type(check.get("passed")) is bool:
                scores.append(
                    {
                        "name": "check."
                        + str(check.get("name", check.get("id"))),
                        "value": int(check["passed"]),
                        "reason": check.get("error") or "",
                    }
                )
        answer = directory / "answer.md"
        now = datetime.now(timezone.utc)
        self.client.trace(
            id=mapping["trace_id"],
            name=run["case_id"] + "/" + run["variant"],
            project_name=self.project,
            start_time=datetime.fromisoformat(run["started_at"])
            if run.get("started_at")
            else now,
            end_time=datetime.fromisoformat(run["ended_at"])
            if run.get("ended_at")
            else now,
            input={
                "case_id": run["case_id"],
                "case_sha256": raw.get("case_sha256"),
            },
            output={
                "answer": answer.read_text(encoding="utf-8")
                if answer.is_file()
                else None,
                "score": raw.get("score"),
                "accepted": raw.get("accepted"),
            },
            metadata={
                "run_id": run["run_id"],
                "assessment": assessment,
                "usage": raw.get("usage"),
                "timing_source": "recorded"
                if run.get("started_at")
                else "sync_time_only",
                "artifact_refs": [
                    {"artifact_id": a["artifact_id"], "name": a["name"]}
                    for a in run["artifacts"]
                ],
            },
            feedback_scores=scores,
        )
        calls = [
            row["call"]
            for row in records(directory / "requests.jsonl")
            if row.get("event") == "request"
        ]
        current = self.service.store.run(run["run_id"])
        current["opik"] = mapping
        tool_parents = {}
        for call_id in calls:
            call = call_detail(directory, call_id)
            span_id = mapping["span_ids"].setdefault(str(call_id), remote_id())
            self.service.store.update_run(current)
            end = call["end"] or {}
            for response in call["responses"]:
                value = response.get("value", {})
                if value.get("type") == "ToolCallDone":
                    tool_parents[value["id"]] = span_id
            self.client.span(
                id=span_id,
                trace_id=mapping["trace_id"],
                name=f"model/{call_id}",
                type="llm",
                project_name=self.project,
                input=call["request"],
                output={"responses": call["responses"], "end": call["end"]},
                start_time=datetime.fromisoformat(end["started_at"])
                if end.get("started_at")
                else now,
                end_time=datetime.fromisoformat(end["ended_at"])
                if end.get("ended_at")
                else now,
                metadata={
                    "run_id": run["run_id"],
                    "call_id": call_id,
                    "usage": end.get("raw_usage"),
                    "timing_source": "recorded"
                    if end.get("started_at")
                    else "sync_time_only",
                },
            )
        tool_starts, tool_arguments = {}, {}
        for tool in tool_records(directory):
            execution_id = tool.get("execution_id") or tool["call_id"]
            if tool.get("phase") == "begin":
                if tool.get("at"):
                    tool_starts[execution_id] = tool["at"]
                tool_arguments[execution_id] = tool.get("arguments")
            if tool.get("phase") != "finish":
                continue
            span_id = mapping["tools"].setdefault(execution_id, remote_id())
            self.service.store.update_run(current)
            self.client.span(
                id=span_id,
                trace_id=mapping["trace_id"],
                name=tool["name"],
                type="tool",
                parent_span_id=tool_parents.get(tool["call_id"]),
                start_time=datetime.fromisoformat(tool_starts[execution_id])
                if execution_id in tool_starts
                else now,
                end_time=datetime.fromisoformat(tool["at"])
                if tool.get("at")
                else now,
                project_name=self.project,
                input={
                    "arguments": tool.get("arguments")
                    or tool_arguments.get(execution_id),
                    "cwd": tool.get("cwd") or raw.get("workspace"),
                },
                output=tool.get("result"),
                metadata={
                    "call_id": tool["call_id"],
                    "execution_id": tool.get("execution_id"),
                    "elapsed_seconds": tool["elapsed_seconds"],
                    "timing_source": "recorded"
                    if execution_id in tool_starts
                    else "sync_time_only",
                },
            )

    def get_trace(self, run_id: str) -> dict:
        run = self.service.result(run_id)
        mapping = run.get("opik")
        if not mapping:
            return {
                "status": "not_synced",
                "source": "local",
                "run_id": run_id,
            }
        try:
            trace = plain(self.client.get_trace_content(mapping["trace_id"]))
            return {
                "status": "available",
                "source": "opik",
                "mapping": mapping,
                "trace": trace,
            }
        except Exception as exc:
            return {
                "status": "unavailable",
                "source": "local",
                "mapping": mapping,
                "error": str(exc),
                "assessment": run["assessment"],
            }

    def list_spans(self, run_id: str, *, cursor=None, limit=50) -> dict:
        mapping = self.service.store.run(run_id).get("opik")
        if not mapping:
            return {"status": "not_synced", "rows": [], "next_cursor": None}
        if not 1 <= limit <= 200:
            raise ValueError("分页大小应为 1～200")
        try:
            args = {
                "trace_id": mapping["trace_id"],
                "project_name": self.project,
                "limit": limit + 1,
                "truncate": False,
            }
            if cursor:
                args["last_retrieved_id"] = cursor
            rows = list(
                stream_rows(self.client.rest_client.spans.search_spans(**args))
            )
            return {
                "status": "available",
                "source": "opik",
                "rows": rows[:limit],
                "next_cursor": rows[limit - 1]["id"]
                if len(rows) > limit
                else None,
            }
        except Exception as exc:
            return {
                "status": "unavailable",
                "rows": [],
                "error": str(exc),
                "next_cursor": None,
            }

    def get_experiment_items(
        self, batch_id: str, variant: str, *, cursor=None, limit=50
    ) -> dict:
        experiments = (
            self.service.store.batch(batch_id)
            .get("sync", {})
            .get("experiments", {})
        )
        if variant not in experiments:
            return {"status": "not_synced", "rows": [], "next_cursor": None}
        if not 1 <= limit <= 200:
            raise ValueError("分页大小应为 1～200")
        try:
            args = {
                "experiment_name": experiments[variant]["name"],
                "project_name": self.project,
                "limit": limit + 1,
                "truncate": False,
            }
            if cursor:
                args["last_retrieved_id"] = cursor
            rows = list(
                stream_rows(
                    self.client.rest_client.experiments.stream_experiment_items(
                        **args
                    )
                )
            )
            return {
                "status": "available",
                "source": "opik",
                "rows": rows[:limit],
                "next_cursor": rows[limit - 1]["id"]
                if len(rows) > limit
                else None,
            }
        except Exception as exc:
            return {
                "status": "unavailable",
                "rows": [],
                "error": str(exc),
                "next_cursor": None,
            }
