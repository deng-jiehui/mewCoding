"""长任务重复大页定位的提示只在本轮内容确实相同时出现。"""

import pytest

from mewcode.agent.progress import TurnProgress
from mewcode.providers.base import ToolUseBlock
from mewcode.tools import ToolResult


def observe(state, *pages, name="read_file", fail=False, active=True):
    calls, results = [], {}
    for i, p in enumerate(pages):
        uid = str(i)
        calls.append(
            ToolUseBlock(uid, name, {"path": "private.py", "offset": p * 100 + 1})
        )
        results[uid] = ToolResult(("confidential_" + str(p)) * 150, is_error=fail)
    state.observe(calls, results, track_pages=active)


def test_unchanged_pages_can_be_revisited_across_plan_without_reusing_old_permissions():
    state = TurnProgress()
    for i in range(7):
        observe(state, i)
    observe(state, 0, name="update_plan")
    observe(state, 0)
    assert "连续重读" not in state.hint(True, 10)
    observe(state, 1)
    note = state.hint(True, 10)
    assert "连续重读" in note and "最后" in note and "编辑" in note
    assert "private" not in note and "confidential" not in note
    assert "连续重读" not in state.hint(False, 10)
    assert "连续重读" not in state.hint(True, 1)
    assert "read_file" not in state.repeated
    assert not state._spans


@pytest.mark.parametrize("event", ["edit_file", "run_command", "new", "error", "off"])
def test_cycle_ends_on_mutation_new_evidence_or_missing_result(event):
    state = TurnProgress()
    observe(state, 1, 2, 3)
    observe(state, 1, 2)
    assert "连续重读" in state.hint(True, 10)
    if event == "new":
        observe(state, 1, 5)
    elif event == "error":
        observe(state, 2, fail=True)
    elif event == "off":
        observe(state, 2, active=False)
    else:
        observe(state, 2, name=event)
        observe(state, 1, 2)
    assert "连续重读" not in state.hint(True, 10)


def test_small_repeated_calls_and_one_repeated_page_do_not_look_like_a_scan():
    state = TurnProgress()
    observe(state, 1, 1, 1)
    observe(state, 1, 1)
    assert "连续重读" not in state.hint(True, 8)
    for i in range(8):
        for j in range(3):
            call = ToolUseBlock(str(j), "read_file", {"path": "x.py", "offset": j})
            state.observe([call], {str(j): ToolResult("ok")}, track_pages=True)
    assert "连续重读" not in state.hint(True, 8)


def test_archived_content_and_old_offsets_are_not_retained():
    state = TurnProgress()
    for i in range(100):
        observe(state, i)
    observe(state, 0, 1)
    assert "连续重读" not in state.hint(True, 8)
    assert "private.py" not in repr(state) and "confidential_" not in repr(state)
