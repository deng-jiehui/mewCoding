"""已执行检查失败后，补读文件不应抹掉下一步修复需求。"""

import pytest

from mewcode.agent.progress import TurnProgress
from mewcode.providers.base import ToolCallDone
from mewcode.tools import ToolResult
from mewcode.tools.spans import ReadSpan


def observe(state, name, result):
    call = ToolCallDone("call", name, {"command": "pytest"})
    state.observe([call], {call.id: result})


@pytest.mark.parametrize(
    "name,result",
    [
        ("run_command", ToolResult("broken", True, 1, True)),
        ("edit_file", ToolResult("行号超出本轮最近一次读取范围", True)),
        ("edit_file", ToolResult("请先用 read_file 直接读取完整的目标行", True)),
        ("edit_file", ToolResult("文件已变化，拒绝覆盖。", True)),
        ("edit_file", ToolResult("定义预检未写入，第 2 行存在缩进问题。", True)),
        ("write_file", ToolResult("文件预检未写入，第 2 行括号未闭合。", True)),
    ],
)
def test_reading_the_file_after_a_fixable_failure_still_prompts_for_action(
    name, result
):
    state = TurnProgress()
    observe(state, name, result)
    observe(state, "read_file", ToolResult("1│return count"))
    assert state.needs_action(True, 4)
    assert not state.needs_action(False, 4)
    assert not state.needs_action(True, 1)
    observe(state, "edit_file", ToolResult("已经更新"))
    assert not state.needs_action(True, 4)


@pytest.mark.parametrize(
    "name,denial",
    [
        ("run_command", "权限拒绝"),
        ("edit_file", "权限拒绝: 行号超出本轮最近一次读取范围"),
        ("edit_file", "hook 拦截: 文件已变化"),
    ],
)
def test_denied_writes_and_fresh_verification_end_a_pending_correction(name, denial):
    state = TurnProgress()
    observe(state, "run_command", ToolResult("failure", True, 5, True))
    observe(state, name, ToolResult(denial, True))
    observe(state, "read_file", ToolResult("source"))
    assert not state.needs_action(True, 5)
    observe(state, "run_command", ToolResult("failure", True, 5, True))
    observe(state, "run_command", ToolResult("ok", False, 0, True))
    observe(state, "read_file", ToolResult("source"))
    assert not state.needs_action(True, 5)


def test_out_of_range_error_discloses_only_the_visible_span_of_this_turn():
    span = ReadSpan.record("now", b"a\nb\nc\nd\ne\n", 2, 4)
    with pytest.raises(ValueError, match="2-4"):
        span.replace("now", b"a\nb\nc\nd\ne\n", 1, 4, "x")
    with pytest.raises(ValueError) as mismatch:
        span.replace("previous", b"a\nb\nc\nd\ne\n", 1, 4, "x")
    assert "2-4" not in str(mismatch.value)


def test_concrete_target_replaces_the_line_number_suggestion_in_structured_mode():
    state = TurnProgress()
    observe(state, "edit_file", ToolResult("行号超出本轮最近一次读取范围", True))
    hint = state.hint(True, 5, by_definition=True)
    assert "target" in hint and "start_line" not in hint
    assert "start_line" in state.hint(True, 5)
    assert "target" not in state.hint(False, 5, by_definition=True)
    assert "target" not in state.hint(True, 1, by_definition=True)
