"""评测专用 Provider 记录器：所有请求共用，未知用量不补零。"""

from __future__ import annotations

from dataclasses import fields, is_dataclass
from datetime import datetime, timezone
import json
import math
from pathlib import Path
from time import perf_counter

from mewcode.errors import ProviderError
from mewcode.providers.base import Done, Provider


def serializable(value):
    if is_dataclass(value):
        return {"type": type(value).__name__, **{
            field.name: serializable(getattr(value, field.name))
            for field in fields(value)
        }}
    if isinstance(value, dict):
        return {key: serializable(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [serializable(item) for item in value]
    return value


def validate_rates(rates: dict | None) -> None:
    if rates is None:
        return
    if not rates.get("currency") or not rates.get("source"):
        raise ValueError("费率必须注明币种和可核验来源")
    for key in ("input", "output", "cache_read", "cache_write"):
        value = rates.get(key)
        if (type(value) not in {int, float} or not math.isfinite(value)
                or value < 0):
            raise ValueError("必须提供完整的每百万 token 费率")


def normalize_usage(raw, protocol: str) -> dict | None:
    if not isinstance(raw, dict):
        return None
    inputs = raw.get("input_tokens", raw.get("prompt_tokens"))
    outputs = raw.get("output_tokens", raw.get("completion_tokens"))
    read = raw.get("cache_read_input_tokens", (
        raw.get("prompt_tokens_details") or {}
    ).get("cached_tokens", 0))
    write = raw.get("cache_creation_input_tokens", 0)
    if any(type(v) is not int or v < 0
           for v in (inputs, outputs, read, write)):
        return None
    if protocol == "openai" and (read > inputs or write):
        return None
    return {
        "input_tokens": inputs, "output_tokens": outputs,
        "cache_read_input_tokens": read, "cache_creation_input_tokens": write,
        "total_tokens": inputs + outputs + (
            read + write if protocol == "anthropic" else 0
        ),
    }


class _ResponseBuffer:
    """合并同一请求的连续文本，保留文本、思考与工具事件的顺序。"""

    def __init__(self, append):
        self._append = append
        self._row = None
        self._parts = []

    def append(self, row):
        value = row.get("value", {})
        kind = value.get("type") if row.get("event") == "response" else None
        block_type = {"TextDelta": "TextBlock",
                      "ThinkingDelta": "ThinkingBlock"}.get(kind)
        if block_type is None:
            self.flush()
            self._append(row)
            return
        if self._row is not None and (
            self._row["call"] != row["call"]
            or self._row["value"]["type"] != block_type
        ):
            self.flush()
        if self._row is None:
            self._row = {**row, "value": {**value, "type": block_type}}
        self._parts.append(value["text"])

    def flush(self):
        if self._row is not None:
            self._row["value"]["text"] = "".join(self._parts)
            self._append(self._row)
            self._row = None
            self._parts = []


def compact_requests(source: Path, target: Path) -> None:
    """为旧评测生成合并文本副本，不改原档，也不补造结束或用量。"""
    with source.open(encoding="utf-8") as original, target.open(
        "x", encoding="utf-8",
    ) as output:
        def append(row):
            output.write(json.dumps(row, ensure_ascii=False) + "\n")

        buffer = _ResponseBuffer(append)
        for line in original:
            if line.strip():
                buffer.append(json.loads(line))
        buffer.flush()


class RecordedProvider(Provider):
    """摘要、执行与溢出重试都通过此实例，不以主循环轮数代替调用数。"""

    def __init__(self, inner: Provider, path: Path, *, protocol: str,
                 max_calls: int, rates: dict | None = None,
                 before_request=None, capture_timestamps=False,
                 request_metadata=None) -> None:
        validate_rates(rates)
        self.inner = inner
        self.path = path
        self.protocol = protocol
        self.max_calls = max_calls
        self.rates = rates
        self.calls = []
        self.limit_rejections = 0
        self.before_request = before_request
        self.capture_timestamps = capture_timestamps
        self.request_metadata = request_metadata
        path.touch(exist_ok=False)

    def append(self, row):
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")

    async def stream(self, messages, *, system=None, tools=None):
        if len(self.calls) >= self.max_calls:
            self.limit_rejections += 1
            self.append({"event": "limit", "max_calls": self.max_calls})
            raise ProviderError("评测模型调用次数上限已达到")
        if self.before_request is not None:
            try:
                self.before_request(len(self.calls) + 1)
            except RuntimeError as exc:
                raise ProviderError(str(exc)) from exc
        started = perf_counter()
        row = {"call": len(self.calls) + 1, "done": False, "raw_usage": None,
               "usage": None, "error": None,
               "started_at": datetime.now(timezone.utc).isoformat()}
        self.calls.append(row)
        self.append({"event": "request", "call": row["call"],
                     **({"configuration": self.request_metadata}
                        if self.request_metadata else {}),
                     **({"started_at": row["started_at"]}
                        if self.capture_timestamps else {}),
                     "system": serializable(system),
                     "messages": serializable(messages),
                     "tools": serializable(tools)})
        responses = _ResponseBuffer(self.append)
        try:
            async for event in self.inner.stream(
                messages, system=system, tools=tools,
            ):
                if "first_event_seconds" not in row:
                    row["first_event_seconds"] = perf_counter() - started
                responses.append({"event": "response", "call": row["call"],
                                  "value": serializable(event)})
                if isinstance(event, Done):
                    row["done"] = True
                    row["raw_usage"] = event.usage
                    # 摘要消费者收到 Done 就停止，不能等生成器回收才计量。
                    row["usage"] = normalize_usage(event.usage, self.protocol)
                yield event
        except Exception as exc:
            row["error"] = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            # 异常或消费者提前关闭时也保留已收到的文本，完成性由 end 记录描述。
            responses.flush()
            row["elapsed_seconds"] = perf_counter() - started
            row["ended_at"] = datetime.now(timezone.utc).isoformat()
            self.append({"event": "end", **row})

    def usage(self) -> dict:
        complete = bool(self.calls) and all(
            call["done"] and call["usage"] is not None
            and call["error"] is None
            for call in self.calls
        )
        keys = ("input_tokens", "output_tokens", "cache_read_input_tokens",
                "cache_creation_input_tokens", "total_tokens")
        totals = {key: sum((call["usage"] or {}).get(key, 0)
                           for call in self.calls) for key in keys}
        cost = None
        if complete and self.rates:
            billable_input = totals["input_tokens"] - (
                totals["cache_read_input_tokens"] if self.protocol == "openai"
                else 0
            )
            cost = sum((
                billable_input * self.rates["input"],
                totals["output_tokens"] * self.rates["output"],
                totals["cache_read_input_tokens"] * self.rates["cache_read"],
                (totals["cache_creation_input_tokens"]
                 * self.rates["cache_write"]),
            )) / 1_000_000
        return {
            "complete": complete, "calls": len(self.calls),
            "missing_calls": sum(not call["done"] or call["usage"] is None
                                 or call["error"] is not None
                                 for call in self.calls),
            **{key: totals[key] if complete else None for key in keys},
            "observed_tokens": totals["total_tokens"],
            "monetary_cost": cost,
            "currency": self.rates["currency"] if self.rates else None,
            "rate_source": self.rates["source"] if self.rates else None,
        }
