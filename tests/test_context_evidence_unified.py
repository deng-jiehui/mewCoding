"""T3 统一证据正文、工具结果预览和压缩视图。"""

import pytest

from mewcode.agent.events import AgentDone
from mewcode.agent.loop import AgentLoop
from mewcode.compaction.offload import Offloader
from mewcode.context import EvidenceStore, capture_repository
from mewcode.conversation import Conversation
from mewcode.providers.base import (
    Done,
    Message,
    Provider,
    ToolCallDone,
    ToolResultBlock,
)
from mewcode.tools.base import Tool, ToolContext, ToolResult
from mewcode.tools.registry import ToolRegistry


class _Provider(Provider):
    def __init__(self, scripts):
        self.scripts = list(scripts)

    async def stream(self, messages, *, system=None, tools=None):
        for event in self.scripts.pop(0):
            yield event


class _LargeTool(Tool):
    name = "large_tool"

    async def run(self, ctx, **kwargs):
        return ToolResult("原始正文\n" * 4000)


class _SequenceTool(Tool):
    name = "sequence_tool"

    def __init__(self):
        self.calls = 0

    async def run(self, ctx, **kwargs):
        self.calls += 1
        return ToolResult(f"结果 {self.calls}")


@pytest.mark.asyncio
async def test_agent_history_binds_tool_result_to_evidence(tmp_path):
    from mewcode.context.runtime import StateTracker

    tracker = StateTracker(tmp_path, "task", "main")
    registry = ToolRegistry()
    registry.register(_LargeTool())
    conv = Conversation()
    conv.add("user", "执行")
    loop = AgentLoop(
        _Provider([
            [
                ToolCallDone("same-id", "large_tool", {}),
                Done("tool_use", None),
            ],
            [Done("end_turn", None)],
        ]),
        registry,
        ToolContext(cwd=tmp_path),
        state_tracker=tracker,
    )

    events = [event async for event in loop.run(conv, system="s", tools=[])]

    assert events[-1] == AgentDone("completed")
    result = conv.messages[2].content[0]
    assert isinstance(result, ToolResultBlock)
    assert result.evidence_id == tracker.state.evidence[0].id
    assert result.evidence_id in result.content
    from xml.etree import ElementTree

    notice = ElementTree.fromstring(result.content.rsplit("\n", 1)[1])
    assert notice.attrib == {
        "id": result.evidence_id, "tool": "large_tool", "call-id": "same-id",
    }


@pytest.mark.asyncio
async def test_reused_call_id_keeps_distinct_evidence_bindings(tmp_path):
    from mewcode.context.runtime import StateTracker

    tracker = StateTracker(tmp_path, "task", "main")
    registry = ToolRegistry()
    registry.register(_SequenceTool())
    conv = Conversation()
    conv.add("user", "执行两次")
    loop = AgentLoop(
        _Provider([
            [
                ToolCallDone("same-id", "sequence_tool", {}),
                ToolCallDone("same-id", "sequence_tool", {}),
                Done("tool_use", None),
            ],
            [Done("end_turn", None)],
        ]),
        registry,
        ToolContext(cwd=tmp_path),
        state_tracker=tracker,
    )

    events = [event async for event in loop.run(conv, system="s", tools=[])]

    assert events[-1] == AgentDone("completed")
    results = conv.messages[2].content
    assert len({block.evidence_id for block in results}) == 2
    assert len(tracker.state.evidence) == 2
    assert [ref.content_hash for ref in tracker.state.evidence] == [
        tracker.evidence_store.read_evidence(
            block.evidence_id
        ).ref.content_hash
        for block in results
    ]
    assert "结果 1" in results[0].content
    assert "结果 2" in results[1].content


def test_offloader_reuses_evidence_without_second_body(tmp_path):
    store = EvidenceStore(tmp_path, "task", "main")
    snapshot = capture_repository(tmp_path)
    ref = store.record_tool_result(
        ToolCallDone("same-id", "large_tool", {}),
        ToolResult("原始正文\n" * 4000),
        before=snapshot,
        after=snapshot,
    )
    block = ToolResultBlock(
        "same-id", "截断预览\n" * 6000, evidence_id=ref.id,
    )
    view = Offloader(tmp_path).apply_view(
        [
            # 直接构造消息，保证证据块参与裁剪。
            Message("user", [block]),
            Message(
                "user", [ToolResultBlock("tail-1", "x")],
            ),
            Message(
                "user", [ToolResultBlock("tail-2", "x")],
            ),
        ],
        est_total=200_001,
        context_window=200_000,
        evidence_store=store,
    )

    content = view[0].content[0].content
    assert ref.id in content
    assert "原始正文" in content
    assert not (tmp_path / ".mewcode" / "tool-results").exists()


def test_evidence_source_attributes_escape_and_reach_both_protocols():
    from xml.etree import ElementTree

    from mewcode.agent.loop import _evidence_notice
    from mewcode.providers.openai import _serialize as openai_serialize
    from mewcode.providers.anthropic import _serialize as anthropic_serialize

    values = ('ev-<&"', 'tool-<&"', 'call-<&"')
    content = _evidence_notice("原始结果", *values)
    notice = ElementTree.fromstring(content.split("\n", 1)[1])
    assert tuple(notice.attrib.values()) == values
    message = Message("user", [ToolResultBlock(values[2], content)])
    assert openai_serialize(message)[0]["content"] == content
    assert anthropic_serialize(message)["content"][0]["content"] == content


def test_result_without_tracker_keeps_original_content(tmp_path):
    loop = AgentLoop(_Provider([]), ToolRegistry(), ToolContext(cwd=tmp_path))
    result = loop._result_block(
        ToolCallDone("call", "tool", {}), ToolResult("原始结果"),
    )
    assert result.content == "原始结果" and result.evidence_id is None
