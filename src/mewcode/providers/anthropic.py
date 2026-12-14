"""Anthropic Messages API 后端：POST {base_url}/v1/messages，SSE 流式。"""

from __future__ import annotations

import json
from typing import AsyncIterator

import httpx

from mewcode.config import Config
from mewcode.errors import ProviderError
from mewcode.providers.base import (
    Done,
    Message,
    Provider,
    ReminderBlock,
    StreamEvent,
    SystemBlock,
    TextBlock,
    TextDelta,
    ThinkingDelta,
    ToolCallDone,
    ToolResultBlock,
    ToolSpec,
    TRUNCATED_STOP_REASONS,
    ToolUseBlock,
    normalize_system,
    reminder_text,
)
from mewcode.providers.sse import iter_sse

_API_VERSION = "2023-06-01"


def _serialize(m: Message) -> dict:
    """内部 Message → Anthropic content 结构。"""
    if isinstance(m.content, str):
        return {"role": m.role, "content": m.content}
    blocks = []
    for b in m.content:
        if isinstance(b, TextBlock):
            blocks.append({"type": "text", "text": b.text})
        elif isinstance(b, ToolUseBlock):
            blocks.append(
                {"type": "tool_use", "id": b.id, "name": b.name, "input": b.input}
            )
        elif isinstance(b, ToolResultBlock):
            blk: dict = {
                "type": "tool_result",
                "tool_use_id": b.tool_use_id,
                "content": b.content,
            }
            if b.is_error:
                blk["is_error"] = True
            blocks.append(blk)
        elif isinstance(b, ReminderBlock):
            blocks.append({"type": "text", "text": reminder_text(b.text)})
    return {"role": m.role, "content": blocks}


class AnthropicProvider(Provider):
    def __init__(
        self, config: Config, client: httpx.AsyncClient | None = None
    ) -> None:
        self._cfg = config
        # client 可注入：测试时传入挂 MockTransport 的实例
        self._client = client or httpx.AsyncClient(timeout=config.request_timeout)

    def _payload(
        self,
        messages: list[Message],
        system: "str | list[SystemBlock] | None",
        tools: list[ToolSpec] | None,
    ) -> dict:
        body: dict = {
            "model": self._cfg.model,
            "max_tokens": self._cfg.max_tokens,
            "messages": [_serialize(m) for m in messages],
            "stream": True,
        }
        if sys_blocks := normalize_system(system):
            # 前缀缓存：只在最后一个 cache 块上设断点（此前内容全部进缓存）
            sys_payload = [{"type": "text", "text": b.text} for b in sys_blocks]
            if self._cfg.cache_prompt:
                last = max((i for i, b in enumerate(sys_blocks) if b.cache), default=None)
                if last is not None:
                    sys_payload[last]["cache_control"] = {"type": "ephemeral"}
            body["system"] = sys_payload
        if tools:
            tool_payload = [
                {"name": t.name, "description": t.description, "input_schema": t.parameters}
                for t in tools
            ]
            if self._cfg.cache_prompt:
                tool_payload[-1]["cache_control"] = {"type": "ephemeral"}
            body["tools"] = tool_payload
        if self._cfg.thinking_budget > 0:
            # extended thinking 与 temperature 互斥，不传 temperature
            body["thinking"] = {
                "type": "enabled",
                "budget_tokens": self._cfg.thinking_budget,
            }
        return body

    async def stream(
        self,
        messages: list[Message],
        *,
        system: "str | list[SystemBlock] | None" = None,
        tools: list[ToolSpec] | None = None,
    ) -> AsyncIterator[StreamEvent]:
        cfg = self._cfg
        headers = {"x-api-key": cfg.api_key, "anthropic-version": _API_VERSION}
        url = f"{cfg.base_url}/v1/messages"
        try:
            async with self._client.stream(
                "POST", url, headers=headers, json=self._payload(messages, system, tools)
            ) as resp:
                if resp.status_code != 200:
                    snippet = (await resp.aread())[:300].decode(errors="replace")
                    raise ProviderError(f"HTTP {resp.status_code}: {snippet}")

                stop_reason: str | None = None
                usage: dict | None = None
                pending: dict[int, dict] = {}  # index → 进行中的 tool_use 块
                argument_error: ProviderError | None = None
                async for evt in iter_sse(resp):
                    if evt.event == "error":
                        raise ProviderError(f"API error 事件: {evt.data[:300]}")
                    try:
                        data = json.loads(evt.data)
                    except json.JSONDecodeError as e:
                        raise ProviderError(f"SSE data JSON 解析失败: {e}") from e

                    if evt.event == "content_block_start":
                        cb = data.get("content_block", {})
                        if cb.get("type") == "tool_use":
                            pending[data.get("index", 0)] = {
                                "id": cb.get("id", ""),
                                "name": cb.get("name", ""),
                                "buf": "",
                            }
                    elif evt.event == "content_block_delta":
                        delta = data.get("delta", {})
                        dtype = delta.get("type")
                        if dtype == "thinking_delta":
                            yield ThinkingDelta(delta.get("thinking", ""))
                        elif dtype == "text_delta":
                            yield TextDelta(delta.get("text", ""))
                        elif dtype == "input_json_delta":
                            slot = pending.get(data.get("index", 0))
                            if slot is not None:
                                slot["buf"] += delta.get("partial_json", "")
                        # signature_delta 等忽略
                    elif evt.event == "content_block_stop":
                        slot = pending.pop(data.get("index", 0), None)
                        if slot is not None:
                            try:
                                args = json.loads(slot["buf"] or "{}")
                            except json.JSONDecodeError as e:
                                argument_error = ProviderError(
                                    f"工具 {slot['name']} 参数 JSON 解析失败: {e}"
                                )
                            else:
                                yield ToolCallDone(slot["id"], slot["name"], args)
                    elif evt.event == "message_start":
                        # input/cache 字段在 message_start 的 usage 里
                        usage = {
                            **(usage or {}),
                            **(data.get("message", {}).get("usage") or {}),
                        }
                    elif evt.event == "message_delta":
                        delta = data.get("delta", {})
                        stop_reason = delta.get("stop_reason", stop_reason)
                        usage = {**(usage or {}), **(data.get("usage") or {})}
                    elif evt.event == "message_stop":
                        if argument_error and stop_reason not in TRUNCATED_STOP_REASONS:
                            raise argument_error
                        yield Done(stop_reason, usage)
                        return
                    # message_start / ping 忽略
                if argument_error:
                    raise argument_error
        except httpx.HTTPError as e:
            raise ProviderError(f"网络错误: {e}") from e
