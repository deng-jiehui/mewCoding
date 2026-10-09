"""AnthropicProvider 工具调用：流式解析 + 消息序列化。"""

import json

import httpx
import pytest

from mewcode.config import Config
from mewcode.errors import ProviderError
from mewcode.providers.anthropic import AnthropicProvider, _serialize
from mewcode.providers.base import (
    Done,
    Message,
    ReminderBlock,
    SystemBlock,
    TextBlock,
    TextDelta,
    ToolCallDone,
    ToolResultBlock,
    ToolSpec,
    ToolUseBlock,
)

# tool_use 块参数碎片分两个 delta 到达
SSE_TOOL = (
    'event: message_start\ndata: {"type":"message_start"}\n\n'
    'event: content_block_start\ndata: {"type":"content_block_start","index":0,'
    '"content_block":{"type":"tool_use","id":"tu_1","name":"read_file"}}\n\n'
    'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,'
    '"delta":{"type":"input_json_delta","partial_json":"{\\"path\\":"}}\n\n'
    'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,'
    '"delta":{"type":"input_json_delta","partial_json":" \\"a.py\\"}"}}\n\n'
    'event: content_block_stop\ndata: {"type":"content_block_stop","index":0}\n\n'
    'event: message_delta\ndata: {"type":"message_delta",'
    '"delta":{"stop_reason":"tool_use"},"usage":{"output_tokens":20}}\n\n'
    'event: message_stop\ndata: {"type":"message_stop"}\n\n'
).encode()

# 并行两个 tool_use + 一段正文
SSE_TWO_CALLS = (
    'event: content_block_start\ndata: {"type":"content_block_start","index":0,'
    '"content_block":{"type":"tool_use","id":"t1","name":"read_file"}}\n\n'
    'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,'
    '"delta":{"type":"input_json_delta","partial_json":"{\\"path\\":\\"a\\"}"}}\n\n'
    'event: content_block_stop\ndata: {"type":"content_block_stop","index":0}\n\n'
    'event: content_block_start\ndata: {"type":"content_block_start","index":1,'
    '"content_block":{"type":"tool_use","id":"t2","name":"find_files"}}\n\n'
    'event: content_block_delta\ndata: {"type":"content_block_delta","index":1,'
    '"delta":{"type":"input_json_delta","partial_json":"{\\"pattern\\":\\"*.py\\"}"}}\n\n'
    'event: content_block_stop\ndata: {"type":"content_block_stop","index":1}\n\n'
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


async def test_tool_use_stream_parsed():
    provider = make_provider(lambda req: httpx.Response(200, content=SSE_TOOL))
    events = [e async for e in provider.stream([Message("user", "hi")])]
    assert events == [
        ToolCallDone("tu_1", "read_file", {"path": "a.py"}),
        Done("tool_use", {"output_tokens": 20}),
    ]


async def test_two_tool_calls_in_one_response():
    provider = make_provider(lambda req: httpx.Response(200, content=SSE_TWO_CALLS))
    events = [e async for e in provider.stream([Message("user", "hi")])]
    assert events[:2] == [
        ToolCallDone("t1", "read_file", {"path": "a"}),
        ToolCallDone("t2", "find_files", {"pattern": "*.py"}),
    ]


async def test_tools_field_in_request():
    captured = {}

    def handler(req: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(req.content)
        return httpx.Response(200, content=SSE_TOOL)

    provider = make_provider(handler)
    spec = ToolSpec("read_file", "读文件", {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]})
    async for _ in provider.stream([Message("user", "hi")], tools=[spec]):
        pass
    tools = captured["body"]["tools"]
    assert tools == [{
        "name": "read_file",
        "description": "读文件",
        "input_schema": spec.parameters,
        "cache_control": {"type": "ephemeral"},  # 工具列表末尾断点
    }]


async def test_tool_use_bad_json_raises():
    bad = (
        'event: content_block_start\ndata: {"type":"content_block_start","index":0,'
        '"content_block":{"type":"tool_use","id":"t1","name":"x"}}\n\n'
        'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,'
        '"delta":{"type":"input_json_delta","partial_json":"{bad"}}\n\n'
        'event: content_block_stop\ndata: {"type":"content_block_stop","index":0}\n\n'
    ).encode()
    provider = make_provider(lambda req: httpx.Response(200, content=bad))
    with pytest.raises(ProviderError, match="参数"):
        async for _ in provider.stream([Message("user", "hi")]):
            pass


def test_serialize_assistant_with_tool_use():
    m = Message("assistant", [TextBlock("看一下"), ToolUseBlock("tu_1", "read_file", {"path": "a"})])
    out = _serialize(m)
    assert out["role"] == "assistant"
    assert out["content"][0] == {"type": "text", "text": "看一下"}
    assert out["content"][1] == {
        "type": "tool_use", "id": "tu_1", "name": "read_file", "input": {"path": "a"}
    }


def test_serialize_tool_result():
    m = Message("user", [ToolResultBlock("tu_1", "文件内容", is_error=True)])
    out = _serialize(m)
    assert out["role"] == "user"
    assert out["content"][0] == {
        "type": "tool_result",
        "tool_use_id": "tu_1",
        "content": "文件内容",
        "is_error": True,
    }


def test_serialize_reminder_block():
    m = Message("user", [TextBlock("问"), ReminderBlock("只读模式")])
    out = _serialize(m)
    assert out["content"][1] == {
        "type": "text",
        "text": "<system-reminder>\n只读模式\n</system-reminder>",
    }


# ---- Phase 4：system blocks 与 cache_control 断点 ----


async def _captured_body(handler_box, provider, **kw):
    msgs = [Message("user", "hi")]
    async for _ in provider.stream(msgs, **kw):
        pass
    return handler_box["body"]


async def test_system_blocks_breakpoint_on_last_cache_block():
    captured = {}
    provider = make_provider(
        lambda req: (
            captured.update(body=json.loads(req.content)),
            httpx.Response(200, content=SSE_TOOL),
        )[1]
    )
    blocks = [
        SystemBlock("A", cache=True),
        SystemBlock("ENV"),          # 动态块不打断点
        SystemBlock("C", cache=True),
    ]
    body = await _captured_body(captured, provider, system=blocks)
    sysp = body["system"]
    assert [s["text"] for s in sysp] == ["A", "ENV", "C"]
    assert "cache_control" not in sysp[0] and "cache_control" not in sysp[1]
    assert sysp[2]["cache_control"] == {"type": "ephemeral"}


async def test_system_str_compat_no_breakpoint():
    captured = {}
    provider = make_provider(
        lambda req: (
            captured.update(body=json.loads(req.content)),
            httpx.Response(200, content=SSE_TOOL),
        )[1]
    )
    body = await _captured_body(captured, provider, system="hello")
    assert body["system"] == [{"type": "text", "text": "hello"}]


async def test_cache_prompt_off_no_breakpoints():
    captured = {}
    provider = make_provider(
        lambda req: (
            captured.update(body=json.loads(req.content)),
            httpx.Response(200, content=SSE_TOOL),
        )[1],
        cache_prompt=False,
    )
    spec = ToolSpec("t", "d", {"type": "object"})
    body = await _captured_body(
        captured, provider, system=[SystemBlock("A", cache=True)], tools=[spec]
    )
    assert "cache_control" not in body["system"][0]
    assert "cache_control" not in body["tools"][0]


async def test_usage_merges_message_start_and_delta():
    sse = (
        'event: message_start\ndata: {"type":"message_start","message":{'
        '"usage":{"input_tokens":100,"cache_read_input_tokens":80,'
        '"cache_creation_input_tokens":5}}}\n\n'
        'event: message_delta\ndata: {"type":"message_delta",'
        '"delta":{"stop_reason":"end_turn"},"usage":{"output_tokens":20}}\n\n'
        'event: message_stop\ndata: {"type":"message_stop"}\n\n'
    ).encode()
    provider = make_provider(lambda req: httpx.Response(200, content=sse))
    events = [e async for e in provider.stream([Message("user", "hi")])]
    assert events[-1] == Done("end_turn", {
        "input_tokens": 100,
        "cache_read_input_tokens": 80,
        "cache_creation_input_tokens": 5,
        "output_tokens": 20,
    })
