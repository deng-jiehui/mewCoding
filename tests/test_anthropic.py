"""AnthropicProvider 单测：MockTransport 回放 SSE 流。"""

import json

import httpx
import pytest

from mewcode.config import Config
from mewcode.errors import ProviderError
from mewcode.providers.anthropic import AnthropicProvider
from mewcode.providers.base import Done, Message, TextDelta, ThinkingDelta
from mewcode.providers.factory import create_provider

SSE_BODY = (
    'event: message_start\ndata: {"type":"message_start"}\n\n'
    'event: content_block_start\ndata: {"type":"content_block_start","index":0,'
    '"content_block":{"type":"thinking","thinking":""}}\n\n'
    'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,'
    '"delta":{"type":"thinking_delta","thinking":"想一下"}}\n\n'
    'event: content_block_stop\ndata: {"type":"content_block_stop","index":0}\n\n'
    'event: content_block_start\ndata: {"type":"content_block_start","index":1,'
    '"content_block":{"type":"text","text":""}}\n\n'
    'event: content_block_delta\ndata: {"type":"content_block_delta","index":1,'
    '"delta":{"type":"text_delta","text":"你好"}}\n\n'
    'event: content_block_delta\ndata: {"type":"content_block_delta","index":1,'
    '"delta":{"type":"text_delta","text":"！"}}\n\n'
    'event: content_block_stop\ndata: {"type":"content_block_stop","index":1}\n\n'
    'event: message_delta\ndata: {"type":"message_delta",'
    '"delta":{"stop_reason":"end_turn"},"usage":{"output_tokens":12}}\n\n'
    'event: message_stop\ndata: {"type":"message_stop"}\n\n'
).encode()


def make_provider(handler, **kw):
    cfg = Config(
        protocol="anthropic",
        model="claude-test",
        base_url="https://api.anthropic.com",
        api_key="k",
        **kw,
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return AnthropicProvider(cfg, client)


async def test_stream_events():
    provider = make_provider(lambda req: httpx.Response(200, content=SSE_BODY),
                             thinking_budget=2048)
    events = [e async for e in provider.stream([Message("user", "hi")])]
    assert events == [
        ThinkingDelta("想一下"),
        TextDelta("你好"),
        TextDelta("！"),
        Done("end_turn", {"output_tokens": 12}),
    ]


async def test_request_headers_url_and_body():
    captured = {}

    def handler(req: httpx.Request) -> httpx.Response:
        captured["url"] = str(req.url)
        captured["headers"] = req.headers
        captured["body"] = json.loads(req.content)
        return httpx.Response(200, content=SSE_BODY)

    provider = make_provider(handler, thinking_budget=2048)
    async for _ in provider.stream([Message("user", "hi")], system="sys"):
        pass

    assert captured["url"] == "https://api.anthropic.com/v1/messages"
    assert captured["headers"]["x-api-key"] == "k"
    assert captured["headers"]["anthropic-version"] == "2023-06-01"
    body = captured["body"]
    assert body["thinking"] == {"type": "enabled", "budget_tokens": 2048}
    assert "temperature" not in body  # thinking 开启时不传 temperature
    assert body["system"] == [{"type": "text", "text": "sys"}]
    assert body["stream"] is True


async def test_no_thinking_field_when_budget_zero():
    captured = {}

    def handler(req: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(req.content)
        return httpx.Response(200, content=SSE_BODY)

    provider = make_provider(handler)  # thinking_budget 默认 0
    async for _ in provider.stream([Message("user", "hi")]):
        pass
    assert "thinking" not in captured["body"]


async def test_error_event_raises():
    body = (
        'event: error\ndata: {"type":"error","error":'
        '{"type":"overloaded_error","message":"过载"}}\n\n'
    ).encode()
    provider = make_provider(lambda req: httpx.Response(200, content=body))
    with pytest.raises(ProviderError, match="error"):
        async for _ in provider.stream([Message("user", "hi")]):
            pass


async def test_non_200_raises():
    provider = make_provider(
        lambda req: httpx.Response(401, content=b'{"error":{"message":"bad key"}}')
    )
    with pytest.raises(ProviderError, match="401"):
        async for _ in provider.stream([Message("user", "hi")]):
            pass


def test_factory():
    cfg = Config(protocol="anthropic", model="m", base_url="u", api_key="k")
    assert isinstance(create_provider(cfg), AnthropicProvider)
