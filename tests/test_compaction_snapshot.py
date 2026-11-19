"""T3 摘要压缩与任务快照集成。"""

import json

import pytest

from mewcode.compaction.estimate import CHARS_PER_TOKEN, TokenEstimator
from mewcode.compaction.offload import Offloader
from mewcode.compaction.summarize import TAIL_TOKENS, Summarizer
from mewcode.context.runtime import StateTracker
from mewcode.conversation import Conversation
from mewcode.providers.base import (
    Done, Message, Provider, ReminderBlock, ToolCallDone,
)


class JsonProvider(Provider):
    def __init__(self, text):
        self.text = text

    async def stream(self, messages, *, system=None, tools=None):
        payload = json.loads(self.text)
        yield ToolCallDone("contract", "update_contract", {
            "contract_changes": payload["contract_changes"],
        })
        yield ToolCallDone("state", "update_state", {
            "summary": payload["summary"],
            "state_changes": payload["state_changes"],
        })
        yield Done("end_turn", None)


def _tail():
    size = (TAIL_TOKENS // 5) * CHARS_PER_TOKEN + 10
    return [Message("user", "x" * size) for _ in range(5)]


@pytest.mark.asyncio
async def test_summary_persists_candidate_in_existing_boundary_reminder(tmp_path):
    source = "只允许修改 src/auth/。"
    conv = Conversation()
    conv.add("user", source)
    for message in _tail():
        conv._messages.append(message)
    provider = JsonProvider(
        '{"summary":"范围已确认", "contract_changes":[{'
        '"source_id":"msg-0","changes":[{'
        '"operation":"add","kind":"scope",'
        '"text":"只允许修改 src/auth/。",'
        '"source_quote":"只允许修改 src/auth/。"}]}],'
        '"state_changes":{"phase":"实现中"}}'
    )
    summarizer = Summarizer(tmp_path)
    tracker = StateTracker(tmp_path, "task", "main")

    kind = await summarizer.compact(
        conv, provider, Offloader(tmp_path),
        TokenEstimator("openai", 200_000, 8192), tracker=tracker,
    )

    assert kind == "summary"
    assert tracker.contract.revision == 1
    assert "<context-snapshot" in conv.messages[0].content[0].text
    assert "只允许修改 src/auth/。" in conv.messages[0].content[0].text


@pytest.mark.asyncio
async def test_invalid_candidate_keeps_previous_snapshot(tmp_path):
    conv = Conversation()
    conv.add("user", "必须保留这条用户要求")
    conv.add("user", [ReminderBlock(
        '<context-snapshot through-message="msg-old">旧快照</context-snapshot>'
    )])
    for message in _tail():
        conv._messages.append(message)
    provider = JsonProvider(
        '{"summary":"新摘要", "contract_changes":[{'
        '"source_id":"unknown","changes":[]}],"state_changes":{}}'
    )

    kind = await Summarizer(tmp_path).compact(
        conv, provider, Offloader(tmp_path),
        TokenEstimator("openai", 200_000, 8192),
        tracker=StateTracker(tmp_path, "task", "main"),
    )

    assert kind == "summary"
    assert "旧快照" in conv.messages[0].content[0].text
    assert "必须保留这条用户要求" in conv.messages[0].content[0].text
