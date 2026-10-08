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
    StreamEvent,
    TextDelta,
    ThinkingDelta,
)
from mewcode.providers.sse import iter_sse

_API_VERSION = "2023-06-01"


class AnthropicProvider(Provider):
    def __init__(
        self, config: Config, client: httpx.AsyncClient | None = None
    ) -> None:
        self._cfg = config
        # client 可注入：测试时传入挂 MockTransport 的实例
        self._client = client or httpx.AsyncClient(timeout=config.request_timeout)

    def _payload(self, messages: list[Message], system: str | None) -> dict:
        body: dict = {
            "model": self._cfg.model,
            "max_tokens": self._cfg.max_tokens,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "stream": True,
        }
        if system:
            body["system"] = system
        if self._cfg.thinking_budget > 0:
            # extended thinking 与 temperature 互斥，不传 temperature
            body["thinking"] = {
                "type": "enabled",
                "budget_tokens": self._cfg.thinking_budget,
            }
        return body

    async def stream(
        self, messages: list[Message], *, system: str | None = None
    ) -> AsyncIterator[StreamEvent]:
        cfg = self._cfg
        headers = {"x-api-key": cfg.api_key, "anthropic-version": _API_VERSION}
        url = f"{cfg.base_url}/v1/messages"
        try:
            async with self._client.stream(
                "POST", url, headers=headers, json=self._payload(messages, system)
            ) as resp:
                if resp.status_code != 200:
                    snippet = (await resp.aread())[:300].decode(errors="replace")
                    raise ProviderError(f"HTTP {resp.status_code}: {snippet}")

                stop_reason: str | None = None
                usage: dict | None = None
                async for evt in iter_sse(resp):
                    if evt.event == "error":
                        raise ProviderError(f"API error 事件: {evt.data[:300]}")
                    try:
                        data = json.loads(evt.data)
                    except json.JSONDecodeError as e:
                        raise ProviderError(f"SSE data JSON 解析失败: {e}") from e

                    if evt.event == "content_block_delta":
                        delta = data.get("delta", {})
                        dtype = delta.get("type")
                        if dtype == "thinking_delta":
                            yield ThinkingDelta(delta.get("thinking", ""))
                        elif dtype == "text_delta":
                            yield TextDelta(delta.get("text", ""))
                        # signature_delta 等忽略
                    elif evt.event == "message_delta":
                        delta = data.get("delta", {})
                        stop_reason = delta.get("stop_reason", stop_reason)
                        usage = data.get("usage", usage)
                    elif evt.event == "message_stop":
                        yield Done(stop_reason, usage)
                    # message_start / content_block_start / content_block_stop / ping 忽略
        except httpx.HTTPError as e:
            raise ProviderError(f"网络错误: {e}") from e
