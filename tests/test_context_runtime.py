"""真实工具与 AgentLoop 的状态接线；仅用脚本 Provider 隔离网络。"""

import asyncio
import sys

import pytest

from mewcode import context as api
from mewcode.agent.events import AgentDone
from mewcode.agent.loop import AgentLoop
from mewcode.conversation import Conversation
from mewcode.errors import ProviderError
from mewcode.providers.base import Done, Provider, ToolCallDone
from mewcode.tools.base import Tool, ToolContext
from mewcode.tools.command import RunCommandTool
from mewcode.tools.file_tools import ReadFileTool, WriteFileTool
from mewcode.tools.registry import ToolRegistry


class ScriptProvider(Provider):
    def __init__(self, scripts):
        self.scripts = list(scripts)

    async def stream(self, messages, *, system=None, tools=None):
        for event in self.scripts.pop(0):
            if isinstance(event, BaseException):
                raise event
            yield event


async def drive(tmp_path, scripts, *, maximum=30, tools=(), tracker=None):
    from mewcode.context.runtime import StateTracker

    tracker = tracker or StateTracker(tmp_path, "task", "main")
    registry = ToolRegistry()
    for tool in (ReadFileTool(), WriteFileTool(), RunCommandTool(), *tools):
        registry.register(tool)
    conv = Conversation()
    conv.add("user", "执行任务")
    loop = AgentLoop(
        ScriptProvider(scripts), registry, ToolContext(cwd=tmp_path),
        max_iterations=maximum, state_tracker=tracker,
    )
    events = [e async for e in loop.run(conv, system="s", tools=[])]
    return tracker, events, conv


async def test_file_changes_and_raw_output_are_recorded(tmp_path):
    content = "line\n" * 2500
    scripts = [
        [ToolCallDone("w", "write_file", {
            "path": "code.py", "content": content,
        }), Done("tool_use", None)],
        [ToolCallDone("r", "read_file", {
            "path": "code.py",
        }), Done("tool_use", None)],
        [Done("end_turn", None)],
    ]
    tracker, events, conv = await drive(tmp_path, scripts)
    assert events[-1] == AgentDone("completed")
    state = tracker.store.load_state()
    assert state.lifecycle == "waiting"
    assert state.items == ()  # 不根据工具名称编造语义进度
    assert state.modified_files == (str((tmp_path / "code.py").resolve()),)
    assert [ref.call_id for ref in state.evidence] == ["w", "r"]
    read = tracker.evidence_store.read_evidence(state.evidence[1].id)
    assert "2500│line" in read.content
    assert "截断" not in read.content
    assert "截断" in conv.messages[4].content[0].content


async def test_nonzero_exit_records_failure_despite_no_tool_error(tmp_path):
    command = f'"{sys.executable}" -c "import sys; sys.exit(3)"'
    tracker, events, _ = await drive(tmp_path, [
        [ToolCallDone("test", "run_command", {"command": command}),
         Done("tool_use", None)],
        [Done("end_turn", None)],
    ])
    ref, = tracker.state.evidence
    assert ref.exit_code == 3 and ref.outcome == "failed"
    assert events[-1] == AgentDone("completed")
    assert tracker.state.lifecycle == "waiting"
    assert tracker.state.last_error


@pytest.mark.parametrize(
    ("scripts", "maximum", "lifecycle", "reason"),
    [
        ([[ProviderError("连接失败")]], 30, "failed", "error"),
        ([[asyncio.CancelledError()]], 30, "cancelled", "cancelled"),
        ([[ToolCallDone("r", "read_file", {"path": "missing"}),
           Done("tool_use", None)]], 1, "budget_exhausted", "max_iterations"),
        ([[ToolCallDone("u", "missing", {}), Done("tool_use", None)]] * 2,
         30, "failed", "unknown_tool"),
    ],
)
async def test_stop_reasons_persist(
    tmp_path, scripts, maximum, lifecycle, reason,
):
    tracker, events, _ = await drive(tmp_path, scripts, maximum=maximum)
    state = tracker.store.load_state()
    assert events[-1] == AgentDone(reason)
    assert state.lifecycle == lifecycle
    assert state.stop_reason == reason
    assert state.recovery_hint
    assert state.next_action is None


class CancelTool(Tool):
    name = "cancel"

    async def run(self, ctx, **kwargs):
        raise asyncio.CancelledError()


async def test_interrupted_tool_has_cancelled_evidence_and_paired_history(
    tmp_path,
):
    tracker, events, conv = await drive(
        tmp_path,
        [[ToolCallDone("c", "cancel", {}), Done("tool_use", None)]],
        tools=[CancelTool()],
    )
    ref, = tracker.store.load_state().evidence
    assert ref.outcome == "cancelled"
    assert events[-1] == AgentDone("cancelled")
    assert conv.messages[2].content[0].is_error


async def test_storage_failure_warns_and_does_not_stop_agent(
    tmp_path, monkeypatch,
):
    from mewcode.context.runtime import StateTracker

    tracker = StateTracker(tmp_path, "task", "main")

    def fail(*args):
        raise OSError("磁盘只读")

    monkeypatch.setattr(tracker.store, "save_state", fail)
    _, events, _ = await drive(
        tmp_path, [[Done("end_turn", None)]], tracker=tracker,
    )
    assert events[-1] == AgentDone("completed")
    warnings = [e for e in events if type(e).__name__ == "StateWarning"]
    assert warnings and "磁盘只读" in warnings[0].message
    assert tracker.state.lifecycle == "waiting"


async def test_unexpected_error_saves_failure_before_propagating(tmp_path):
    from mewcode.context.runtime import StateTracker

    tracker = StateTracker(tmp_path, "task", "main")
    with pytest.raises(RuntimeError, match="unexpected"):
        await drive(
            tmp_path, [[RuntimeError("unexpected")]], tracker=tracker,
        )
    assert tracker.store.load_state().lifecycle == "failed"


async def test_parallel_state_updates_reject_stale_revision(tmp_path):
    from mewcode.context.runtime import StateTracker

    tracker = StateTracker(tmp_path, "task", "main")
    results = await asyncio.gather(
        tracker.update_state(
            api.StateChanges(phase="修复"), expected_revision=0, cwd=tmp_path,
        ),
        tracker.update_state(
            api.StateChanges(phase="验证"), expected_revision=0, cwd=tmp_path,
        ),
        return_exceptions=True,
    )
    assert sum(isinstance(r, api.WorkingState) for r in results) == 1
    assert sum(isinstance(r, api.StateRevisionError) for r in results) == 1
    assert tracker.store.load_state().revision == 1


async def test_disabled_tracking_does_not_retain_full_output(tmp_path):
    (tmp_path / "large.txt").write_text("x\n" * 2500, encoding="utf-8")
    registry = ToolRegistry()
    registry.register(ReadFileTool())
    result = await registry.execute(
        ToolContext(cwd=tmp_path), "read_file", {"path": "large.txt"},
    )
    assert "截断" in result.content
    assert result.raw_content is None


async def test_closing_event_stream_saves_interrupted_state(tmp_path):
    from mewcode.context.runtime import StateTracker

    tracker = StateTracker(tmp_path, "task", "main")
    conv = Conversation()
    conv.add("user", "go")
    loop = AgentLoop(
        ScriptProvider([[Done("end_turn", None)]]), ToolRegistry(),
        ToolContext(cwd=tmp_path), state_tracker=tracker,
    )
    stream = loop.run(conv, system="s", tools=[])
    await anext(stream)
    await stream.aclose()
    assert tracker.store.load_state().lifecycle == "cancelled"
