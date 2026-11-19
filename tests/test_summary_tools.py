"""摘要专用候选工具：完整提交、严格参数与单次调用降级。"""

import json

import pytest

from mewcode.compaction.estimate import TokenEstimator
from mewcode.compaction.offload import Offloader
from mewcode.compaction.summarize import Summarizer
from mewcode.context.runtime import StateTracker
from mewcode.context.summary_tools import parse_tool_candidates, summary_tools
from mewcode.conversation import Conversation
from mewcode.providers.base import Done, Provider, TextDelta, ToolCallDone
from test_compaction_snapshot import _tail


def submissions():
    return [
        ToolCallDone("contract", "update_contract", {
            "contract_changes": [{"source_id": "msg-0", "changes": [{
                "operation": "add", "kind": "scope",
                "text": "只允许修改 shipping.py。",
                "source_quote": "只允许修改 shipping.py。",
            }]}],
        }),
        ToolCallDone("state", "update_state", {
            "summary": "保留修改范围，下一步修复运费边界。",
            "state_changes": {"phase": "修复中"},
        }),
    ]


def test_tool_candidates_reuse_contract_and_state_validation():
    candidate = parse_tool_candidates(submissions())
    assert candidate.contract_changes["msg-0"][0].kind == "scope"
    assert candidate.state_changes.phase == "修复中"
    assert candidate.summary == "保留修改范围，下一步修复运费边界。"
    assert {tool.name for tool in summary_tools()} == {
        "update_contract", "update_state",
    }


@pytest.mark.parametrize("invalid", [
    "missing", "duplicate", "unknown", "kind", "state", "identity", "id",
])
def test_tool_candidates_reject_incomplete_or_invalid_payloads(invalid):
    calls = submissions()
    if invalid == "missing":
        calls.pop()
    elif invalid == "duplicate":
        calls.append(calls[0])
    elif invalid == "unknown":
        calls[1] = ToolCallDone("other", "write_file", calls[1].input)
    elif invalid == "kind":
        change = calls[0].input["contract_changes"][0]["changes"][0]
        change["kind"] = "behavior"
    elif invalid == "state":
        calls[1].input["state_changes"] = {"diagnostics": "非法状态字段"}
    elif invalid == "identity":
        calls[0].input["task_id"] = "forged"
    else:
        calls[1] = ToolCallDone(calls[0].id, calls[1].name, calls[1].input)
    with pytest.raises(ValueError):
        parse_tool_candidates(calls)


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", [
    None, "missing", "plain_json", "source", "unfinished",
])
async def test_summary_requires_both_tools_and_applies_candidates_once(
    tmp_path, invalid,
):
    calls = submissions()
    if invalid == "source":
        calls[0].input["contract_changes"][0]["source_id"] = "unknown"
    if invalid == "missing":
        calls.pop()

    class SubmissionProvider(Provider):
        count = 0

        async def stream(self, messages, *, system=None, tools=None):
            self.count += 1
            if invalid == "plain_json":
                yield TextDelta(json.dumps({
                    "summary": "只有 JSON，未调用两个工具。",
                    "contract_changes": [], "state_changes": {},
                }))
            else:
                for call in calls:
                    yield call
            if invalid != "unfinished":
                yield Done("tool_calls", {
                    "input_tokens": 100, "output_tokens": 20,
                })

    conv = Conversation()
    conv.add("user", "只允许修改 shipping.py。")
    for message in _tail():
        conv.add(message.role, message.content)
    tracker = StateTracker(tmp_path, "task", "main")
    provider = SubmissionProvider()
    summarizer = Summarizer(tmp_path)
    kind = await summarizer.compact(
        conv, provider, Offloader(tmp_path),
        TokenEstimator("openai", 200_000, 4096), tracker=tracker,
    )
    assert provider.count == 1
    assert summarizer.usage["input"] == (0 if invalid == "unfinished" else 100)
    if invalid is None:
        assert kind == "summary"
        assert tracker.contract.revision == 1
        assert tracker.state.phase == "修复中"
        assert "context-snapshot" in conv.messages[0].content[0].text
    else:
        assert tracker.contract.revision == 0
        assert tracker.state.phase is None
        assert "只允许修改 shipping.py。" in conv.messages[0].content[0].text
        if invalid in {"missing", "plain_json", "unfinished"}:
            assert kind == "snip"
