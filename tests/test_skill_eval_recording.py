"""评测响应合并记录，同时保持实时事件和异常用量边界。"""

import hashlib
import json

import pytest

from mewcode.errors import ProviderError
from mewcode.providers.base import (
    Done, Provider, TextDelta, ThinkingDelta, ToolCallDone,
)
from scripts.skill_eval_recording import RecordedProvider


def read_rows(path):
    return [json.loads(line) for line in path.read_text(
        encoding="utf-8",
    ).splitlines()]


async def test_text_is_delivered_immediately_but_written_as_one_block(tmp_path):
    path = tmp_path / "requests.jsonl"
    fragments = [TextDelta("我"), TextDelta("会"), TextDelta("先\n检查")]

    class Fragmented(Provider):
        async def stream(self, messages, *, system=None, tools=None):
            for fragment in fragments:
                yield fragment
            assert [row["event"] for row in read_rows(path)] == ["request"]
            yield Done("stop", {"input_tokens": 10, "output_tokens": 3})

    recorder = RecordedProvider(Fragmented(), path, protocol="openai",
                                max_calls=1)
    stream = recorder.stream([])
    assert await anext(stream) is fragments[0]
    assert read_rows(path) == [{
        "event": "request", "call": 1, "system": None,
        "messages": [], "tools": None,
    }]
    remaining = [event async for event in stream]
    assert remaining[:2] == fragments[1:]
    values = [row["value"] for row in read_rows(path)
              if row["event"] == "response"]
    assert values[0] == {"type": "TextBlock", "text": "我会先\n检查"}
    assert values[1]["type"] == "Done"
    assert recorder.usage()["total_tokens"] == 13


async def test_blocks_keep_thinking_tool_and_text_order(tmp_path):
    class Mixed(Provider):
        async def stream(self, messages, *, system=None, tools=None):
            yield ThinkingDelta("先")
            yield ThinkingDelta("定位")
            yield TextDelta("读取")
            yield TextDelta("文件")
            yield ToolCallDone("read", "read_file", {"path": "a.py"})
            yield TextDelta("已")
            yield TextDelta("读取")
            yield Done("stop", None)

    recorder = RecordedProvider(Mixed(), tmp_path / "requests.jsonl",
                                protocol="openai", max_calls=1)
    events = [event async for event in recorder.stream([])]
    assert len(events) == 8
    values = [row["value"] for row in read_rows(recorder.path)
              if row["event"] == "response"]
    assert [v["type"] for v in values] == [
        "ThinkingBlock", "TextBlock", "ToolCallDone", "TextBlock", "Done",
    ]
    assert [v["text"] for v in values if "text" in v] == [
        "先定位", "读取文件", "已读取",
    ]


@pytest.mark.parametrize("stop", ["error", "close"])
async def test_partial_text_is_flushed_without_claiming_completion(
    tmp_path, stop,
):
    class Partial(Provider):
        async def stream(self, messages, *, system=None, tools=None):
            yield TextDelta("尚未")
            yield TextDelta("完成")
            raise ProviderError("模拟中断")

    recorder = RecordedProvider(Partial(), tmp_path / "requests.jsonl",
                                protocol="openai", max_calls=1)
    stream = recorder.stream([])
    await anext(stream)
    await anext(stream)
    if stop == "error":
        with pytest.raises(ProviderError, match="模拟中断"):
            await anext(stream)
    else:
        await stream.aclose()
    rows = read_rows(recorder.path)
    assert rows[-2]["value"] == {"type": "TextBlock", "text": "尚未完成"}
    assert rows[-1]["event"] == "end" and not rows[-1]["done"]
    assert recorder.usage()["total_tokens"] is None


def test_compact_copy_preserves_calls_source_and_unfinished_request(tmp_path):
    from scripts.skill_eval_recording import compact_requests

    source = tmp_path / "requests.jsonl"
    rows = [
        {"event": "request", "call": 1},
        {"event": "response", "call": 1,
         "value": {"type": "TextDelta", "text": "第一"}},
        {"event": "response", "call": 1,
         "value": {"type": "TextDelta", "text": "轮"}},
        {"event": "end", "call": 1, "done": True},
        {"event": "request", "call": 2},
        {"event": "response", "call": 2,
         "value": {"type": "TextDelta", "text": "未结束"}},
    ]
    source.write_text("".join(json.dumps(row) + "\n" for row in rows),
                      encoding="utf-8")
    original = hashlib.sha256(source.read_bytes()).hexdigest()
    target = tmp_path / "requests.compact.jsonl"
    compact_requests(source, target)
    output = read_rows(target)
    assert output == [rows[0], {
        "event": "response", "call": 1,
        "value": {"type": "TextBlock", "text": "第一轮"},
    }, rows[3], rows[4], {
        "event": "response", "call": 2,
        "value": {"type": "TextBlock", "text": "未结束"},
    }]
    assert hashlib.sha256(source.read_bytes()).hexdigest() == original
    with pytest.raises(FileExistsError):
        compact_requests(source, target)
