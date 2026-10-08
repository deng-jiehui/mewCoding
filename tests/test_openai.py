"""OpenAIProvider 单测：MockTransport 回放 SSE 流。"""

import json

import httpx
import pytest

from mewcode.config import Config
from mewcode.errors import ProviderError
from mewcode.providers.base import Done, Message, TextDelta, ThinkingDelta
from mewcode.providers.factory import create_provider
from mewcode.providers.openai import OpenAIProvider

SSE_BODY = (
    'data: {"choices":[{"delta":{"reasoning_content":"推理中"},"index":0}]}\n\n'
    'data: {"choices":[{"delta":{"content":"答案"},"index":0}]}\n\n'
    'data: {"choices":[{"delta":{},"finish_reason":"stop","index":0}],'
    '"usage":{"total_tokens":9}}\n\n'
    'data: [DONE]\n\n'
).encode()


def make_provider(handler):
    cfg = Config(
        protocol="openai",
        model="gpt-test",
        base_url="https://api.openai.com/v1",
        api_key="k",
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return OpenAIProvider(cfg, client)


async def test_stream_events():
    provider = make_provider(lambda req: httpx.Response(200, content=SSE_BODY))
    events = [e async for e in provider.stream([Message("user", "hi")])]
    assert events == [
        ThinkingDelta("推理中"),
        TextDelta("答案"),
        Done("stop", {"total_tokens": 9}),
    ]


async def test_request_headers_url_and_system_message():
    captured = {}

    def handler(req: httpx.Request) -> httpx.Response:
        captured["url"] = str(req.url)
        captured["headers"] = req.headers
        captured["body"] = json.loads(req.content)
        return httpx.Response(200, content=SSE_BODY)

    provider = make_provider(handler)
    async for _ in provider.stream([Message("user", "hi")], system="sys"):
        pass

    assert captured["url"] == "https://api.openai.com/v1/chat/completions"
    assert captured["headers"]["authorization"] == "Bearer k"
    msgs = captured["body"]["messages"]
    assert msgs[0] == {"role": "system", "content": "sys"}
    assert msgs[1] == {"role": "user", "content": "hi"}
    assert captured["body"]["stream"] is True


async def test_non_200_raises():
    provider = make_provider(
        lambda req: httpx.Response(401, content=b'{"error":{"message":"bad key"}}')
    )
    with pytest.raises(ProviderError, match="401"):
        async for _ in provider.stream([Message("user", "hi")]):
            pass


def test_factory():
    cfg = Config(protocol="openai", model="m", base_url="u", api_key="k")
    assert isinstance(create_provider(cfg), OpenAIProvider)
