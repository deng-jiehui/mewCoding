"""T4：沿用子 Agent 入口验证隔离、证据与恢复。"""

import asyncio
import json

import pytest

from mewcode.context.runtime import StateTracker
from mewcode.conversation import Conversation
from mewcode.memory.session import SessionStore
from mewcode.providers.base import (
    Done, Provider, TextDelta, ToolCallDone,
)
from mewcode.subagent.manager import BackgroundManager
from mewcode.subagent.runner import launch_fork, run_once
from mewcode.tools.context import ReadEvidenceTool
from test_subagent_runner import _deps

pytestmark = pytest.mark.asyncio


def persisted_deps(tmp_path, scripts=()):
    deps, emitted, _ = _deps(tmp_path, scripts=scripts)
    async def approve(tool, detail):
        return "y"

    deps.permission_ask = approve
    store = SessionStore(tmp_path)
    store.bind(deps.parent_conv)
    store.new_session()
    deps.parent_conv.listener = store
    store.history_rebuilt()
    tracker = StateTracker(tmp_path, store.session_id, "main")
    deps.parent_ctx.evidence_store = tracker.evidence_store
    deps.registry.register(ReadEvidenceTool(tracker.evidence_store))
    return deps, store, emitted


async def test_child_evidence_isolated_and_parent_gets_explicit_refs(tmp_path):
    deps, store, _ = persisted_deps(tmp_path, scripts=[
        [ToolCallDone("same", "read_file", {}), Done("tool_use", None)],
        [TextDelta("已检查"), Done("end_turn", None)],
    ])
    handle = launch_fork("检查文件", deps)
    sibling = launch_fork("另一任务", deps)
    mgr = BackgroundManager()
    info = mgr.spawn(handle, "fork", "检查文件")
    await info.task

    refs = handle.state_tracker.state.evidence
    assert len(refs) == 1
    assert refs[0].agent_id != "main"
    assert handle.state_tracker.state.task_id == store.session_id
    tool = deps.registry.get("read_evidence")
    own = await tool.run(handle.ctx, refs[0].id)
    other = await tool.run(sibling.ctx, refs[0].id)
    parent = await tool.run(deps.parent_ctx, refs[0].id)
    assert not own.is_error and '"content": "ok"' in own.content
    assert other.is_error
    assert not parent.is_error
    assert refs[0].id in mgr.notices[-1]
    assert refs[0].id in info.evidence_ids


async def test_child_jsonl_and_manifest_keep_identity_without_credentials(
    tmp_path
):
    deps, store, _ = persisted_deps(tmp_path, scripts=[
        [TextDelta("完成"), Done("end_turn", {"input_tokens": 5})],
    ])
    handle = launch_fork("检查", deps)
    mgr = BackgroundManager()
    info = mgr.spawn(handle, "fork", "检查")
    await info.task

    root = tmp_path / ".mewcode" / "sessions" / store.session_id / "subagents"
    archive = root / f"{handle.agent_id}.jsonl"
    records = json.loads((root / "tasks.json").read_text("utf-8"))
    record = records["agents"][handle.agent_id]
    assert archive.exists()
    assert record["task_ref"] == "t1"
    assert record["status"] == "done"
    assert record["usage"]["input"] == 5
    assert "api_key" not in json.dumps(records)
    assert "base_url" not in json.dumps(records)
    assert len(store.list_sessions()) == 1
    assert "检查" in archive.read_text("utf-8")


async def test_restart_restores_tasks_lazily_and_appends_original_jsonl(
    tmp_path
):
    deps, store, _ = persisted_deps(tmp_path, scripts=[
        [TextDelta("第一遍"), Done("end_turn", {"input_tokens": 5})],
        [TextDelta("第二遍"), Done("end_turn", {"input_tokens": 7})],
    ])
    mgr = BackgroundManager()
    first = mgr.spawn(launch_fork("检查", deps), "fork", "检查")
    await first.task
    agent_id = first.handle.agent_id
    archive = first.handle.session_store.path
    before = archive.read_bytes()

    restored = BackgroundManager()
    await restored.bind_session(store, deps)
    info = restored.get("t1")
    assert info is not None and info.handle is None
    assert info.status == "done" and info.result == "第一遍"
    assert not restored.notices
    ok, _ = await restored.send_message("t1", "继续检查")
    assert ok
    await info.task
    assert info.handle.agent_id == agent_id
    assert info.handle.session_store.path == archive
    assert archive.read_bytes().startswith(before)
    assert info.result == "第二遍"
    assert info.usage["input"] == 12
    second = restored.spawn(launch_fork("新任务", deps), "fork", "新任务")
    assert second.id == "t2"
    await second.task


async def test_failed_child_and_cancelled_child_are_not_done(tmp_path):
    deps, store, _ = persisted_deps(tmp_path, scripts=[
        [RuntimeError("模型失败")],
    ])
    mgr = BackgroundManager()
    failed = mgr.spawn(launch_fork("检查", deps), "fork", "检查")
    await failed.task
    assert failed.status == "failed"
    assert "模型失败" in failed.error
    assert failed.handle.state_tracker.state.lifecycle == "failed"

    entered = asyncio.Event()

    class Blocking(Provider):
        async def stream(self, messages, *, system=None, tools=None):
            entered.set()
            await asyncio.Event().wait()
            yield Done("end_turn", None)

    deps.provider = Blocking()
    stopped = mgr.spawn(launch_fork("等待", deps), "fork", "等待")
    await entered.wait()
    mgr.stop(stopped.id)
    await stopped.task
    assert stopped.status == "cancelled"
    assert stopped.handle.state_tracker.state.lifecycle == "cancelled"
    assert "status: cancelled" in mgr.notices[-1]
    root = store.path.parent / store.session_id / "subagents"
    records = json.loads((root / "tasks.json").read_text("utf-8"))
    assert records["agents"][stopped.handle.agent_id]["status"] == "cancelled"


async def test_read_evidence_does_not_copy_body_into_another_evidence(
    tmp_path
):
    deps, _, _ = persisted_deps(tmp_path, scripts=[
        [ToolCallDone("call", "read_file", {}), Done("tool_use", None)],
        [TextDelta("完成"), Done("end_turn", None)],
    ])
    handle = launch_fork("检查", deps)
    await run_once(handle)
    ref = handle.state_tracker.state.evidence[0]
    deps.provider.scripts.extend([
        [ToolCallDone("read", "read_evidence", {"evidence_id": ref.id}),
         Done("tool_use", None)],
        [TextDelta("继续完成"), Done("end_turn", None)],
    ])
    handle.conv.add("user", "回读")
    await run_once(handle)
    assert len(handle.state_tracker.state.evidence) == 1
    assert handle.state_tracker.state.active_calls == ()


async def test_resume_command_restores_child_index_and_clear_detaches(
    tmp_path
):
    from mewcode.commands.base import CommandEnv
    from mewcode.commands.builtins import register_builtins
    from mewcode.commands.registry import CommandRegistry, dispatch
    from mewcode.compaction import Compactor
    from test_builtins import Host

    deps, store, _ = persisted_deps(tmp_path)
    original_id = store.session_id
    mgr = BackgroundManager()
    await mgr.bind_session(store, deps)
    info = mgr.spawn(launch_fork("任务", deps), "fork", "任务")
    await info.task
    env = CommandEnv(
        conv=deps.parent_conv, config=deps.config, provider=deps.provider,
        compactor=Compactor(tmp_path, "openai", 200000, 8192),
        session_store=store, tool_ctx=deps.parent_ctx, task_manager=mgr,
        registry=deps.registry,
        context_tracker=StateTracker(tmp_path, original_id, "main"),
    )
    reg, host = CommandRegistry(), Host()
    register_builtins(reg, env)
    await dispatch("/clear", host, reg)
    assert mgr.list() == []
    await dispatch(f"/resume {original_id}", host, reg)
    assert mgr.get("t1") is not None
    assert mgr.get("t1").handle is None


async def test_running_archive_becomes_interrupted_without_replaying(tmp_path):
    deps, store, _ = persisted_deps(tmp_path)
    handle = launch_fork("尚未执行", deps)
    mgr = BackgroundManager()
    # 创建后、执行前退出的记录仍应能被发现。
    from mewcode.subagent.archive import save_handle

    handle.task_ref = "t7"
    save_handle(handle)
    await mgr.bind_session(store, deps)
    info = mgr.get("t7")
    assert info.status == "failed" and "中断" in info.error
    assert info.handle is None and info.task is None
    assert not mgr.notices


async def test_child_compacts_with_own_snapshot_and_preserves_it_on_revive(
    tmp_path
):
    from mewcode.compaction.estimate import CHARS_PER_TOKEN
    from mewcode.compaction.summarize import SUMMARY_SYSTEM, TAIL_TOKENS
    from mewcode.providers.base import ReminderBlock

    deps, _, _ = persisted_deps(tmp_path)

    class SummaryProvider(Provider):
        def __init__(self):
            self.requests = []

        async def stream(self, messages, *, system=None, tools=None):
            self.requests.append((messages, tools))
            if system == SUMMARY_SYSTEM:
                yield ToolCallDone("contract", "update_contract", {
                    "contract_changes": [],
                })
                yield ToolCallDone("state", "update_state", {
                    "summary": "保留规范",
                    "state_changes": {"phase": "检查中"},
                })
            else:
                yield TextDelta("检查完成")
            yield Done("end_turn", None)

    deps.provider = SummaryProvider()
    deps.config.context_window = 32000
    deps.config.max_tokens = 200
    handle = launch_fork("开始", deps)
    handle.conv.add("user", "较早日志" * 8000)
    size = TAIL_TOKENS // 5 * CHARS_PER_TOKEN + 10
    for _ in range(5):
        handle.conv.add("user", "x" * size)
    await run_once(handle)
    assert handle.status == "done"
    assert handle.compression["summary"] == 1
    assert handle.state_tracker.state.phase == "检查中"
    assert any(
        isinstance(block, ReminderBlock) and "context-snapshot" in block.text
        for message in handle.conv.messages
        if isinstance(message.content, list)
        for block in message.content
    )
    assert len(deps.provider.requests) == 2
    compactor = handle.compactor
    handle.conv.add("user", "继续")
    await run_once(handle)
    assert handle.compactor is compactor
    assert len(deps.provider.requests) == 3


async def test_shared_registry_cannot_bypass_child_skill_deny(tmp_path):
    deps, _, _ = persisted_deps(tmp_path)
    deps.registry.get("skill").is_system_tool = True
    handle = launch_fork("任务", deps)
    result = await handle.registry.execute(handle.ctx, "skill", {})
    assert result.is_error
    assert "skill" not in {spec.name for spec in handle.specs}


async def test_cancel_before_background_start_is_persisted_and_notified(
    tmp_path
):
    deps, store, _ = persisted_deps(tmp_path)
    mgr = BackgroundManager()
    info = mgr.spawn(launch_fork("任务", deps), "fork", "任务")
    mgr.stop(info.id)
    await asyncio.gather(info.task, return_exceptions=True)
    await asyncio.sleep(0)
    assert info.status == "cancelled"
    assert any("status: cancelled" in item for item in mgr.notices)
    records = json.loads((store.path.parent / store.session_id / "subagents"
                          / "tasks.json").read_text("utf-8"))
    assert records["agents"][info.handle.agent_id]["status"] == "cancelled"


async def test_fork_inherits_only_evidence_referenced_in_snapshot(tmp_path):
    from mewcode.providers.base import ReminderBlock
    from mewcode.tools.base import ToolResult

    deps, _, _ = persisted_deps(tmp_path)
    own_store = deps.parent_ctx.evidence_store
    from mewcode.context.evidence import RepoSnapshot

    snapshot = RepoSnapshot(root=str(tmp_path))
    def record(name):
        return own_store.record_tool_result(
            ToolCallDone(name, "read_file", {}), ToolResult(name),
            before=snapshot, after=snapshot,
        )

    referenced, hidden = record("参考"), record("未引用")
    deps.parent_conv.add("user", [ReminderBlock(
        f'<context-snapshot><evidence id="{referenced.id}" />'
        '</context-snapshot>'
    )])
    handle = launch_fork("继续", deps)
    tool = handle.registry.get("read_evidence")
    assert not (await tool.run(handle.ctx, referenced.id)).is_error
    assert (await tool.run(handle.ctx, hidden.id)).is_error


async def test_restore_keeps_task_when_one_exported_evidence_is_missing(
    tmp_path
):
    deps, store, emitted = persisted_deps(tmp_path, scripts=[
        [ToolCallDone("r", "read_file", {}), Done("tool_use", None)],
        [TextDelta("已读取"), Done("end_turn", None)],
    ])
    mgr = BackgroundManager()
    info = mgr.spawn(launch_fork("任务", deps), "fork", "任务")
    await info.task
    import shutil

    shutil.rmtree(info.handle.state_tracker.evidence_store.directory)
    restored = BackgroundManager()
    await restored.bind_session(store, deps)
    assert restored.get("t1") is not None
    assert restored.get("t1").result == "已读取"
    assert any("证据" in item for item in emitted)


async def test_overflow_compacts_once_and_preserves_child_identity(tmp_path):
    from mewcode.errors import ProviderError

    deps, _, _ = persisted_deps(tmp_path, scripts=[
        [ProviderError("context length exceeded")],
        [TextDelta("重试完成"), Done("end_turn", None)],
    ])
    handle = launch_fork("任务", deps)
    identity = handle.agent_id
    text, _ = await run_once(handle)
    assert handle.status == "done" and text == "重试完成"
    assert handle.agent_id == identity


async def test_restored_child_does_not_clear_original_snapshot(tmp_path):
    from mewcode.context.policy import SummaryCandidate
    from mewcode.context.state import StateChanges
    from mewcode.subagent.archive import save_handle
    from mewcode.providers.base import ReminderBlock

    deps, store, _ = persisted_deps(tmp_path)
    mgr = BackgroundManager()
    handle = launch_fork("任务", deps)
    info = mgr.spawn(handle, "fork", "任务")
    await info.task
    await handle.state_tracker.apply_summary_candidate(
        SummaryCandidate(summary="检查中", contract_changes={},
                         state_changes=StateChanges(phase="检查中")),
        sources={},
        boundary={"through_message": "msg-1", "coverage": "complete"},
        cwd=tmp_path,
    )
    handle.conv.add("user", [
        ReminderBlock(handle.state_tracker.render_snapshot()),
    ])
    save_handle(handle)
    restored = BackgroundManager()
    await restored.bind_session(store, deps)
    ok, _ = await restored.send_message("t1", "继续")
    assert ok
    await restored.get("t1").task
    assert restored.get("t1").handle.state_tracker.state.phase == "检查中"


async def test_persistence_disabled_keeps_runtime_isolation(tmp_path):
    deps, store, _ = persisted_deps(tmp_path)
    deps.config.session_persist = False
    handle = launch_fork("任务", deps)
    await run_once(handle)
    assert handle.session_store is None
    assert not (store.path.parent / store.session_id / "subagents").exists()
    assert handle.state_tracker is not None


async def test_state_archive_failure_warns_without_failing_child(
    tmp_path, monkeypatch
):
    import mewcode.subagent.archive as archive_module

    deps, _, emitted = persisted_deps(tmp_path, scripts=[
        [TextDelta("完成"), Done("end_turn", None)],
    ])
    def broken_write(path, text):
        raise OSError("磁盘不可写")

    monkeypatch.setattr(archive_module, "atomic_write", broken_write)
    handle = launch_fork("任务", deps)
    text, _ = await run_once(handle)
    assert handle.status == "done" and text == "完成"
    assert any("存档失败" in message for message in emitted)


async def test_missing_tool_blocks_revive_without_calling_provider(tmp_path):
    deps, store, _ = persisted_deps(tmp_path)
    mgr = BackgroundManager()
    info = mgr.spawn(launch_fork("任务", deps), "fork", "任务")
    await info.task
    restored = BackgroundManager()
    await restored.bind_session(store, deps)
    deps.registry.unregister("read_file")
    ok, message = await restored.send_message("t1", "继续")
    assert not ok and "工具缺失" in message
    assert restored.get("t1").task is None


async def test_unreadable_child_history_refuses_resume(tmp_path, monkeypatch):
    from pathlib import Path

    deps, store, _ = persisted_deps(tmp_path)
    mgr = BackgroundManager()
    info = mgr.spawn(launch_fork("任务", deps), "fork", "任务")
    await info.task
    target = info.handle.session_store.path.resolve()
    restored = BackgroundManager()
    await restored.bind_session(store, deps)
    read_text = Path.read_text

    def guarded_read(path, *args, **kwargs):
        if path.resolve() == target:
            raise PermissionError("会话文件不可读")
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", guarded_read)
    ok, message = await restored.send_message("t1", "继续")
    assert not ok and "会话文件不可读" in message
    assert restored.get("t1").task is None


async def test_compaction_usage_is_included_in_child_totals(tmp_path):
    from mewcode.compaction.estimate import CHARS_PER_TOKEN
    from mewcode.compaction.summarize import TAIL_TOKENS

    deps, _, _ = persisted_deps(tmp_path, scripts=[
        [ToolCallDone("contract", "update_contract", {
            "contract_changes": [],
         }),
         ToolCallDone("state", "update_state", {
             "summary": "保留", "state_changes": {},
         }),
         Done("end_turn", {"input_tokens": 80, "output_tokens": 20})],
        [TextDelta("完成"),
         Done("end_turn", {"input_tokens": 30, "output_tokens": 5})],
    ])
    deps.config.context_window = 32000
    deps.config.max_tokens = 200
    handle = launch_fork("任务", deps)
    handle.conv.add("user", "历史" * 16000)
    for _ in range(5):
        handle.conv.add(
            "user", "x" * (TAIL_TOKENS // 5 * CHARS_PER_TOKEN + 10),
        )
    _, usage = await run_once(handle)
    assert usage["input"] == 110 and usage["output"] == 25
    assert handle.usage["input"] == 110


async def test_context_mismatch_warns_on_each_restore_until_new_compaction(
    tmp_path
):
    deps, store, emitted = persisted_deps(tmp_path)
    mgr = BackgroundManager()
    handle = launch_fork("任务", deps)
    info = mgr.spawn(handle, "fork", "任务")
    await info.task
    tracker = handle.state_tracker
    tracker.store.save_context(
        tracker.contract, tracker.state.model_copy(update={"phase": "未确认"}),
        {"through_message": "msg-unconfirmed", "coverage": "complete"},
    )
    for _ in range(2):
        restored = BackgroundManager()
        await restored.bind_session(store, deps)
        ok, _ = await restored.send_message("t1", "继续")
        assert ok
        await restored.get("t1").task
    assert sum("上下文快照恢复失败" in message for message in emitted) == 2


async def test_parallel_children_reusing_call_id_keep_separate_archives(
    tmp_path
):
    from test_subagent_runner import FakeProvider

    deps, store, _ = persisted_deps(tmp_path)
    mgr = BackgroundManager()
    handles = []
    for label in ("甲", "乙"):
        provider = FakeProvider([
            [ToolCallDone("same", "read_file", {}), Done("tool_use", None)],
            [TextDelta(label), Done("end_turn", None)],
        ])
        handles.append(launch_fork(label, deps, provider=provider))
    infos = [mgr.spawn(handle, "fork", label)
             for handle, label in zip(handles, ("甲", "乙"))]
    await asyncio.gather(*(info.task for info in infos))
    refs = [handle.state_tracker.state.evidence[0] for handle in handles]
    assert refs[0].id != refs[1].id
    assert refs[0].agent_id != refs[1].agent_id
    paths = [handle.state_tracker.store.path for handle in handles]
    assert paths[0] != paths[1]
    assert not deps.parent_ctx.evidence_store.directory.is_dir()
    records = json.loads((store.path.parent / store.session_id / "subagents"
                          / "tasks.json").read_text("utf-8"))["agents"]
    results = {records[handle.agent_id]["result"] for handle in handles}
    assert results == {"甲", "乙"}
    for handle, other in ((handles[0], refs[1]), (handles[1], refs[0])):
        result = await handle.registry.get("read_evidence").run(
            handle.ctx, other.id,
        )
        assert result.is_error


async def test_worktree_archive_uses_parent_project_storage(tmp_path):
    from test_subagent_runner import _role
    from mewcode.subagent.runner import launch_role

    deps, store, _ = persisted_deps(tmp_path)
    worktree = tmp_path / "isolated"
    worktree.mkdir()

    class WorktreeManager:
        async def ensure(self, name):
            return worktree, None

    deps.worktree_mgr = WorktreeManager()
    handle = await launch_role(_role(isolation="worktree"), "任务", deps)
    await run_once(handle)
    assert handle.ctx.cwd == worktree
    assert handle.session_store.path.is_relative_to(store.path.parent)
    assert handle.state_tracker.store.path.is_relative_to(
        tmp_path / ".mewcode",
    )
    assert not (worktree / ".mewcode" / "sessions").exists()


@pytest.mark.parametrize("with_context", [False, True])
async def test_restored_worktree_evidence_uses_execution_directory(
    tmp_path, with_context,
):
    from mewcode import context as api
    from mewcode.subagent.archive import read_records, restore_handle
    from mewcode.subagent.archive import save_handle
    from mewcode.subagent.runner import launch_role
    from mewcode.tools.base import ToolResult
    from test_subagent_runner import _role

    deps, store, _ = persisted_deps(tmp_path)
    worktree = tmp_path / "isolated"
    worktree.mkdir()
    source = worktree / "code.py"
    source.write_text("value = 1\n", encoding="utf-8")

    class WorktreeManager:
        async def ensure(self, name):
            return worktree, None

    deps.worktree_mgr = WorktreeManager()
    handle = await launch_role(_role(isolation="worktree"), "任务", deps)
    tracker = handle.state_tracker
    snapshot = api.capture_repository(worktree, paths=[source])
    ref = tracker.evidence_store.record_tool_result(
        ToolCallDone("test", "run_command", {"command": "pytest -q"}),
        ToolResult("1 passed", exit_code=0),
        before=snapshot, after=snapshot,
    )
    state = tracker.state.model_copy(update={"evidence": (ref,)})
    tracker.state = api.apply_state_changes(
        state, api.StateChanges(items=[api.WorkItem(
            id="test", text="验证修改", status="verified",
            evidence_ids=(ref.id,),
        )]), expected_revision=state.revision,
        evidence_store=tracker.evidence_store, cwd=worktree,
    )
    tracker.store.save_state(tracker.state)
    if with_context:
        tracker.snapshot_boundary = {"through_message": "msg-test"}
        tracker.store.save_context(
            tracker.contract, tracker.state, tracker.snapshot_boundary,
        )
    save_handle(handle)
    record = read_records(
        handle.session_store.path.parent, store.session_id,
    )[handle.agent_id]

    restored = await restore_handle(record, deps, store)
    assert restored.state_tracker.state.items[0].status == "verified"
    assert restored.state_tracker.store.path.is_relative_to(
        tmp_path / ".mewcode",
    )
    source.write_text("value = 2\n", encoding="utf-8")
    changed = await restore_handle(record, deps, store)
    assert changed.state_tracker.state.items[0].status == "needs_verification"


@pytest.mark.parametrize("restart", [False, True])
async def test_removed_worktree_refuses_followup(tmp_path, restart):
    from mewcode.subagent.runner import launch_role
    from test_subagent_runner import _role

    deps, store, _ = persisted_deps(tmp_path)
    worktree = tmp_path / "isolated"
    worktree.mkdir()

    class WorktreeManager:
        async def ensure(self, name):
            return worktree, None

        async def finalize(self, path):
            return "保留工作目录"

    deps.worktree_mgr = WorktreeManager()
    handle = await launch_role(_role(isolation="worktree"), "任务", deps)
    manager = BackgroundManager()
    info = manager.spawn(handle, "role", "任务")
    await info.task
    worktree.rmdir()
    if restart:
        manager = BackgroundManager()
        await manager.bind_session(store, deps)
    ok, message = await manager.send_message("t1", "继续")
    assert not ok and "目录已不存在" in message
    assert manager.get("t1").status == "done"


async def test_required_content_over_budget_stops_without_main_model_request(
    tmp_path
):
    deps, _, _ = persisted_deps(tmp_path)
    deps.config.context_window = 500
    deps.config.max_tokens = 100

    class NeverCalled(Provider):
        async def stream(self, messages, *, system=None, tools=None):
            raise AssertionError("必保留内容超限时不应调用模型")
            yield Done("end_turn", None)

    deps.provider = NeverCalled()
    handle = launch_fork("必须保留", deps)
    text, _ = await run_once(handle)
    assert handle.status == "failed"
    assert "预算" in text


async def test_foreground_timeout_adoption_keeps_original_archive(tmp_path):
    deps, store, _ = persisted_deps(tmp_path)
    handle = launch_fork("任务", deps)
    archive = handle.session_store.path
    running = asyncio.create_task(run_once(handle))
    mgr = BackgroundManager()
    info = mgr.adopt(running, handle, "role", "任务")
    await running
    await asyncio.sleep(0)
    assert info.status == "done"
    assert info.handle.session_store.path == archive
    assert len(list(archive.parent.glob("*.jsonl"))) == 1


async def test_foreground_evidence_access_survives_parent_resume(tmp_path):
    deps, store, _ = persisted_deps(tmp_path, scripts=[
        [ToolCallDone("r", "read_file", {}), Done("tool_use", None)],
        [TextDelta("已读取"), Done("end_turn", None)],
    ])
    handle = launch_fork("前台任务", deps)
    await run_once(handle)
    ref = handle.state_tracker.state.evidence[0]
    restored = BackgroundManager()
    await restored.bind_session(store, deps)
    assert restored.list() == []
    tool = deps.registry.get("read_evidence")
    result = await tool.run(deps.parent_ctx, ref.id)
    assert not result.is_error


async def test_finalization_failure_is_saved_as_failed_with_usage(tmp_path):
    deps, store, _ = persisted_deps(tmp_path, scripts=[
        [TextDelta("完成"), Done("end_turn", {"input_tokens": 5})],
    ])
    class BrokenFinalizer:
        async def finalize(self, path):
            raise OSError("收尾失败")

    deps.worktree_mgr = BrokenFinalizer()
    handle = launch_fork("任务", deps)
    handle.worktree = tmp_path
    mgr = BackgroundManager()
    info = mgr.spawn(handle, "fork", "任务")
    await info.task
    records = json.loads((store.path.parent / store.session_id / "subagents"
                          / "tasks.json").read_text("utf-8"))["agents"]
    assert records[handle.agent_id]["status"] == "failed"
    assert info.usage["input"] == 5
    assert "收尾失败" in info.error

