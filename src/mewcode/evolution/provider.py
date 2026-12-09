"""学习提炼使用单次、带输出上限的模型请求。"""

from __future__ import annotations

import httpx

from mewcode.config import Config
from mewcode.errors import ProviderError
from mewcode.providers.anthropic import AnthropicProvider
from mewcode.providers.base import Done, Provider
from mewcode.providers.openai import OpenAIProvider


class BoundedOpenAIProvider(OpenAIProvider):
    def _payload(self, messages, system, tools):
        payload = super()._payload(messages, system, tools)
        payload["max_tokens"] = self._cfg.max_tokens
        return payload


class ReflectionProvider(Provider):
    def __init__(self, config: Config):
        self.config = config

    async def stream(self, messages, *, system=None, tools=None):
        async with httpx.AsyncClient(timeout=self.config.request_timeout) as client:
            if self.config.protocol == "openai":
                provider = BoundedOpenAIProvider(self.config, client=client)
                valid_reasons = {"stop", "tool_calls"}
            else:
                provider = AnthropicProvider(self.config, client=client)
                valid_reasons = {"end_turn", "tool_use", "stop_sequence"}
            async for event in provider.stream(messages, system=system, tools=tools):
                yield event
                if isinstance(event, Done) and event.stop_reason not in valid_reasons:
                    raise ProviderError(f"提炼响应未正常结束：{event.stop_reason}")
