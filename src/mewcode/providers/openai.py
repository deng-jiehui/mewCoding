"""OpenAI Chat Completions 后端：POST {base_url}/chat/completions，SSE 流式。

base_url 按 OpenAI 生态惯例含 /v1，如 https://api.openai.com/v1。
兼容推理模型的 delta.reasoning_content → ThinkingDelta。
"""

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


class OpenAIProvider(Provider):
    def __init__(
        self, config: Config, client: httpx.AsyncClient | None = None
    ) -> None:
        self._cfg = config
        self._client = client or httpx.AsyncClient(timeout=config.request_timeout)

    def _payload(self, messages: list[Message], system: str | None) -> dict:
        msgs = [{"role": "system", "content": system}] if system else []
        msgs += [{"role": m.role, "content": m.content} for m in messages]
        return {
            "model": self._cfg.model,
            "messages": msgs,
            "stream": True,
            "stream_options": {"include_usage": True},
        }

    async def stream(
        self, messages: list[Message], *, system: str | None = None
    ) -> AsyncIterator[StreamEvent]:
        cfg = self._cfg
        headers = {"Authorization": f"Bearer {cfg.api_key}"}
        url = f"{cfg.base_url}/chat/completions"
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
                    if evt.data == "[DONE]":
                        yield Done(stop_reason, usage)
                        return
                    try:
                        data = json.loads(evt.data)
                    except json.JSONDecodeError as e:
                        raise ProviderError(f"SSE data JSON 解析失败: {e}") from e
                    if "error" in data:
                        raise ProviderError(f"API error: {str(data['error'])[:300]}")
                    if data.get("usage"):
                        usage = data["usage"]
                    for choice in data.get("choices", []):
                        delta = choice.get("delta") or {}
                        if rc := delta.get("reasoning_content"):
                            yield ThinkingDelta(rc)
                        if c := delta.get("content"):
                            yield TextDelta(c)
                        if fr := choice.get("finish_reason"):
                            stop_reason = fr
        except httpx.HTTPError as e:
            raise ProviderError(f"网络错误: {e}") from e
