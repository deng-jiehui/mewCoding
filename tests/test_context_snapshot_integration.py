"""T3 摘要候选到 StateTracker 的接线。"""

import pytest

from mewcode.context.policy import parse_summary_output
from mewcode.context.runtime import StateTracker


@pytest.mark.asyncio
async def test_summary_candidate_updates_contract_state_and_boundary(tmp_path):
    tracker = StateTracker(tmp_path, "task", "main")
    candidate = parse_summary_output(
        '{"summary":"完成范围确认", "contract_changes":[{'
        '"source_id":"msg-0","changes":[{'
        '"operation":"add","kind":"scope",'
        '"text":"只允许修改 src/auth/。",'
        '"source_quote":"只允许修改 src/auth/。"}]}],'
        '"state_changes":{"phase":"验证","next_action":"运行回归"}}'
    )

    await tracker.apply_summary_candidate(
        candidate,
        sources={"msg-0": ("user", "只允许修改 src/auth/。")},
        boundary={"through_message": "msg-0", "coverage": "complete"},
        cwd=tmp_path,
    )

    assert tracker.contract.revision == 1
    assert tracker.contract.requirements[0].text == "只允许修改 src/auth/。"
    assert tracker.state.phase == "验证"
    assert tracker.snapshot_boundary["through_message"] == "msg-0"
    assert tracker.store.context_path.exists()


@pytest.mark.asyncio
async def test_empty_candidate_does_not_clear_existing_contract(tmp_path):
    tracker = StateTracker(tmp_path, "task", "main")
    candidate = parse_summary_output(
        '{"summary":"没有新的约束", "contract_changes":[], '
        '"state_changes":{}}'
    )

    await tracker.apply_summary_candidate(
        candidate, sources={},
        boundary={"through_message": "msg-1", "coverage": "complete"},
        cwd=tmp_path,
    )

    assert tracker.contract.revision == 0
    assert tracker.state.revision == 0
