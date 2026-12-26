"""OpenAIProvider 工具调用：流式解析 + 消息序列化。"""

import json

import httpx
import pytest

from mewcode.config import Config
from mewcode.errors import ProviderError
from mewcode.providers.base import (
    Done,
    Message,
    ReminderBlock,
    SystemBlock,
    TextBlock,
    ToolCallDone,
    ToolResultBlock,
    ToolSpec,
    ToolUseBlock,
)
from mewcode.providers.openai import (
    OpenAIProvider,
    _normalize_usage,
    _serialize,
)

# arguments 分片 + finish_reason="tool_calls"
SSE_TOOL = (
    'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"id":"c1",'
    '"type":"function","function":{"name":"read_file","arguments":"{\\"pa"}}]}}]}\n\n'
    'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,'
    '"function":{"arguments":"th\\":\\"a.py\\"}"}}]}}]}\n\n'
    'data: {"choices":[{"index":0,"delta":{},"finish_reason":"tool_calls"}]}\n\n'
    'data: [DONE]\n\n'
).encode()

# 两个并行 tool_calls（index 0/1 交错到达）
SSE_TWO = (
    'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"id":"c1",'
    '"function":{"name":"a","arguments":"{\\"x\\":1}"}},{"index":1,"id":"c2",'
    '"function":{"name":"b","arguments":"{\\"y\\":"}}]}}]}\n\n'
    'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":1,'
    '"function":{"arguments":"2}"}}]}}]}\n\n'
    'data: {"choices":[{"index":0,"delta":{},"finish_reason":"tool_calls"}]}\n\n'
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


async def test_tool_call_arguments_fragments():
    provider = make_provider(lambda req: httpx.Response(200, content=SSE_TOOL))
    events = [e async for e in provider.stream([Message("user", "hi")])]
    assert events[0] == ToolCallDone("c1", "read_file", {"path": "a.py"})
    assert isinstance(events[-1], Done)
    assert events[-1].stop_reason == "tool_calls"


async def test_two_tool_calls_interleaved():
    provider = make_provider(lambda req: httpx.Response(200, content=SSE_TWO))
    events = [e async for e in provider.stream([Message("user", "hi")])]
    calls = [e for e in events if isinstance(e, ToolCallDone)]
    assert calls == [
        ToolCallDone("c1", "a", {"x": 1}),
        ToolCallDone("c2", "b", {"y": 2}),
    ]


async def test_tools_field_in_request():
    captured = {}

    def handler(req: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(req.content)
        return httpx.Response(200, content=SSE_TOOL)

    provider = make_provider(handler)
    spec = ToolSpec("read_file", "读文件", {"type": "object"})
    async for _ in provider.stream([Message("user", "hi")], tools=[spec]):
        pass
    assert captured["body"]["tools"] == [
        {"type": "function", "function": {"name": "read_file", "description": "读文件", "parameters": {"type": "object"}}}
    ]


def test_serialize_assistant_tool_calls():
    m = Message("assistant", [TextBlock("看"), ToolUseBlock("c1", "read_file", {"path": "a"})])
    out = _serialize(m)
    assert len(out) == 1
    msg = out[0]
    assert msg["role"] == "assistant"
    assert msg["content"] == "看"
    tc = msg["tool_calls"][0]
    assert tc["id"] == "c1" and tc["type"] == "function"
    assert tc["function"]["name"] == "read_file"
    assert json.loads(tc["function"]["arguments"]) == {"path": "a"}


def test_serialize_tool_results_expand():
    m = Message("user", [ToolResultBlock("c1", "r1"), ToolResultBlock("c2", "r2")])
    out = _serialize(m)
    assert out == [
        {"role": "tool", "tool_call_id": "c1", "content": "r1"},
        {"role": "tool", "tool_call_id": "c2", "content": "r2"},
    ]


# ---- Phase 4：system 拍平 + reminder + usage 归一化 ----


async def test_system_blocks_flattened_to_single_message():
    captured = {}

    def handler(req: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(req.content)
        return httpx.Response(200, content=SSE_TOOL)

    provider = make_provider(handler)
    blocks = [SystemBlock("A", cache=True), SystemBlock("B")]
    async for _ in provider.stream(
        [Message("user", "hi")], system=blocks
    ):
        pass
    sys_msg = captured["body"]["messages"][0]
    assert sys_msg == {"role": "system", "content": "A\n\nB"}
    assert "cache_control" not in json.dumps(sys_msg)


def test_serialize_reminder_as_text():
    m = Message("user", [TextBlock("问"), ReminderBlock("只读模式")])
    out = _serialize(m)
    assert len(out) == 1
    assert "<system-reminder>" in out[0]["content"]
    assert "只读模式" in out[0]["content"]


def test_normalize_usage_maps_cached_tokens():
    u = {
        "prompt_tokens": 100,
        "completion_tokens": 20,
        "prompt_tokens_details": {"cached_tokens": 80},
    }
    out = _normalize_usage(u)
    assert out["input_tokens"] == 100
    assert out["output_tokens"] == 20
    assert out["cache_read_input_tokens"] == 80
    # 原生键保留
    assert out["prompt_tokens"] == 100
    # 无映射字段时原样返回
    assert _normalize_usage({"total_tokens": 9}) == {"total_tokens": 9}
    assert _normalize_usage(None) is None


def test_feedback_follows_all_tool_results_in_an_openai_batch():
    from mewcode.providers.base import ToolResultBlock

    batch = Message("user", [
        ToolResultBlock("a", "代码片段"),
        ToolResultBlock("b", "搜索结果"),
        ReminderBlock("复核意见与用户习惯"),
    ])
    rows = _serialize(batch)
    assert [item["role"] for item in rows] == ["tool", "tool", "user"]
    assert [item["tool_call_id"] for item in rows[:2]] == ["a", "b"]
    assert "复核意见" in rows[-1]["content"]
