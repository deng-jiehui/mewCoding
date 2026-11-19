"""T5：恢复只补充本地可验证事实，不读取其他会话或调用模型。"""

import json
import subprocess
import xml.etree.ElementTree as ET

import pytest

from mewcode.context.evidence import capture_repository
from mewcode.conversation import Conversation
from mewcode.memory.session import SessionStore
from mewcode.providers.base import Message
from test_builtins import env as command_env  # noqa: F401


def session(root):
    conv = Conversation()
    store = SessionStore(root)
    store.bind(conv)
    store.new_session()
    conv.listener = store
    conv.add("user", "保留原任务")
    return store, conv


def git(root, *args):
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True,
        capture_output=True,
    ).stdout.decode().strip()


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.email", "test@example.invalid")
    git(tmp_path, "config", "user.name", "Test")
    (tmp_path / "code.py").write_text("value = 1\n", encoding="utf-8")
    git(tmp_path, "add", "code.py")
    git(tmp_path, "commit", "-qm", "initial")
    return tmp_path


def test_environment_metadata_roundtrip_is_not_a_message(tmp_path):
    store, _ = session(tmp_path)
    before = store.path.read_bytes()
    snapshot = capture_repository(tmp_path)
    store.save_environment(snapshot)
    restarted = SessionStore(tmp_path)
    assert restarted.load_environment(store.path) == snapshot
    messages, _, warnings = restarted.load_path(store.path)
    assert len(messages) == 1 and not warnings
    assert messages[0].content[0].text == "保留原任务"
    assert store.path.read_bytes().startswith(before)


def test_old_session_without_environment_has_no_baseline(tmp_path):
    store, _ = session(tmp_path)
    assert store.load_environment(store.path) is None


def test_environment_must_match_its_history_prefix(tmp_path):
    store, conv = session(tmp_path)
    store.save_environment(capture_repository(tmp_path))
    conv.replace_range(0, 1, [Message("user", "新的压缩内容")])
    assert store.load_environment(store.path) is None
    current = capture_repository(tmp_path)
    store.save_environment(current)
    assert store.load_environment(store.path) == current


def test_bad_latest_environment_does_not_reuse_older_baseline(tmp_path):
    store, _ = session(tmp_path)
    store.save_environment(capture_repository(tmp_path))
    with store.path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"t": "environment", "snapshot": {}}) + "\n")
    with pytest.raises(ValueError):
        store.load_environment(store.path)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["branch", "head", "worktree"])
async def test_environment_reports_actual_git_changes(repo, change):
    from mewcode.context.recovery import inspect_environment

    store, _ = session(repo)
    store.save_environment(capture_repository(repo))
    if change == "branch":
        git(repo, "checkout", "-qb", "other")
    elif change == "head":
        git(repo, "commit", "--allow-empty", "-qm", "next")
    else:
        (repo / "code.py").write_text("value = 2\n", encoding="utf-8")
    report = await inspect_environment(store, store.path, repo)
    assert change in report.differences
    assert not report.path_changed
    assert report.current is not None and report.previous is not None
    root = ET.fromstring(report.reminder())
    assert root.tag == "resume-check"
    assert root.find("environment").get("status") == "changed"


@pytest.mark.asyncio
async def test_runtime_files_do_not_cause_worktree_change(repo):
    from mewcode.context.recovery import inspect_environment

    store, _ = session(repo)
    store.save_environment(capture_repository(repo))
    runtime = repo / ".mewcode" / "context" / "runtime"
    runtime.mkdir(parents=True)
    (runtime / "state.json").write_text("{}", encoding="utf-8")
    report = await inspect_environment(store, store.path, repo)
    assert not report.differences
    assert report.status == "unchanged"
    assert "不代表当前测试通过" in report.summary()


@pytest.mark.asyncio
async def test_non_git_empty_baseline_is_unknown(tmp_path):
    from mewcode.context.recovery import inspect_environment

    store, _ = session(tmp_path)
    store.save_environment(capture_repository(tmp_path))
    report = await inspect_environment(store, store.path, tmp_path)
    assert report.status == "unknown"
    assert "未跟踪" in report.summary()


@pytest.mark.asyncio
async def test_non_git_tracked_file_deletion_is_visible(tmp_path):
    from mewcode.context.recovery import inspect_environment

    source = tmp_path / "a&.py"
    source.write_text("before", encoding="utf-8")
    store, _ = session(tmp_path)
    store.save_environment(capture_repository(tmp_path, paths=[source]))
    source.unlink()
    report = await inspect_environment(store, store.path, tmp_path)
    assert "files" in report.differences
    root = ET.fromstring(report.reminder())
    assert root.find("environment").get("status") == "changed"
    assert str(source) in report.summary()


@pytest.mark.asyncio
async def test_capture_failure_is_visible_unknown(tmp_path, monkeypatch):
    import mewcode.context.recovery as recovery

    store, _ = session(tmp_path)

    def broken(*args, **kwargs):
        raise OSError("读取仓库失败")

    monkeypatch.setattr(recovery, "capture_repository", broken)
    report = await recovery.inspect_environment(store, store.path, tmp_path)
    assert report.status == "unknown"
    assert "读取仓库失败" in report.summary()
    assert "缺少" in report.summary()


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["completed", "failed", "cancelled"])
async def test_agent_stop_checkpoints_without_extra_model_call(tmp_path, stop):
    import asyncio

    from mewcode.agent.events import AgentDone
    from mewcode.agent.loop import AgentLoop
    from mewcode.errors import ProviderError
    from mewcode.providers.base import Done, Provider, TextDelta
    from mewcode.tools.base import ToolContext
    from mewcode.tools.registry import ToolRegistry

    store, conv = session(tmp_path)

    class OneCall(Provider):
        calls = 0

        async def stream(self, messages, *, system=None, tools=None):
            self.calls += 1
            if stop == "failed":
                raise ProviderError("离线")
            if stop == "cancelled":
                raise asyncio.CancelledError()
            yield TextDelta("结束")
            yield Done("end_turn", None)

    provider = OneCall()
    loop = AgentLoop(provider, ToolRegistry(), ToolContext(cwd=tmp_path))
    events = [event async for event in loop.run(conv, system="s", tools=[])]
    assert isinstance(events[-1], AgentDone)
    assert provider.calls == 1
    assert store.load_environment(store.path) is not None


@pytest.mark.asyncio
async def test_environment_write_failure_warns_and_keeps_reply(
    tmp_path, monkeypatch,
):
    from mewcode.agent.events import AgentDone, StateWarning
    from mewcode.agent.loop import AgentLoop
    from mewcode.tools.base import ToolContext
    from mewcode.tools.registry import ToolRegistry
    from test_builtins import FakeProvider

    store, conv = session(tmp_path)
    append_many = store._append_many

    def broken_environment(rows):
        if rows[0].get("t") == "environment":
            return False
        return append_many(rows)

    monkeypatch.setattr(store, "_append_many", broken_environment)
    loop = AgentLoop(
        FakeProvider(), ToolRegistry(), ToolContext(cwd=tmp_path),
    )
    events = [event async for event in loop.run(conv, system="s", tools=[])]
    assert any(isinstance(event, StateWarning) for event in events)
    assert events[-1] == AgentDone("completed")


@pytest.mark.asyncio
async def test_restore_keeps_applicable_failed_read_evidence(repo):
    from mewcode import context as api
    from mewcode.context.recovery import (
        check_restored_state, inspect_environment,
    )
    from mewcode.context.runtime import StateTracker
    from mewcode.context.state import evolve_state
    from mewcode.providers.base import ToolCallDone
    from mewcode.tools.base import ToolResult

    store, _ = session(repo)
    tracker = StateTracker(repo, store.session_id, "main")
    snapshot = capture_repository(repo, paths=["optional.toml"])
    ref = tracker.evidence_store.record_tool_result(
        ToolCallDone("read", "read_file", {"path": "optional.toml"}),
        ToolResult("文件不存在", is_error=True),
        before=snapshot, after=snapshot,
    )
    # 恢复检查不重新裁决历史事项的语义结论。
    state = evolve_state(tracker.state, evidence=(ref,), items=(
        api.WorkItem(
            id="inspect", text="确认可选配置不存在", status="verified",
            evidence_ids=(ref.id,),
        ),
    ))
    tracker.store.save_state(state)
    store.save_environment(capture_repository(repo))

    restored = StateTracker(repo, store.session_id, "main")
    await restored.restore_context(cwd=repo)
    assert restored.state.items[0].status == "verified"
    report = await inspect_environment(store, store.path, repo)
    report = await check_restored_state(report, restored, repo)

    assert report.evidence == ((ref.id, "valid"),)
    assert report.needs_verification == ()
    assert restored.state.items[0].status == "verified"
    assert restored.state.evidence[0].outcome == "failed"
    assert restored.store.load_state().items[0].status == "verified"


@pytest.mark.asyncio
async def test_unchanged_session_environment_does_not_revive_old_test(repo):
    from mewcode import context as api
    from mewcode.context.recovery import (
        check_restored_state, inspect_environment,
    )
    from mewcode.context.runtime import StateTracker
    from mewcode.providers.base import ToolCallDone
    from mewcode.tools.base import ToolResult

    store, _ = session(repo)
    tracker = StateTracker(repo, store.session_id, "main")
    snapshot = capture_repository(repo)
    ref = tracker.evidence_store.record_tool_result(
        ToolCallDone("test", "run_command", {"command": "pytest -q"}),
        ToolResult("1 passed", exit_code=0), before=snapshot, after=snapshot,
    )
    state = tracker.state.model_copy(update={"evidence": (ref,)})
    state = api.apply_state_changes(
        state, api.StateChanges(items=[api.WorkItem(
            id="test", text="测试通过", status="verified",
            evidence_ids=(ref.id,),
        )]), expected_revision=state.revision,
        evidence_store=tracker.evidence_store, cwd=repo,
    )
    tracker.store.save_state(state)
    (repo / "code.py").write_text("value = 2\n", encoding="utf-8")
    store.save_environment(capture_repository(repo))

    restored = StateTracker(repo, store.session_id, "main")
    await restored.restore_context(cwd=repo)
    report = await inspect_environment(store, store.path, repo)
    report = await check_restored_state(report, restored, repo)
    assert report.status == "unchanged"
    assert report.evidence == ((ref.id, "stale"),)
    assert report.needs_verification == ("test",)
    assert restored.state.items[0].status == "needs_verification"
    assert tracker.evidence_store.read_evidence(ref.id).content == "1 passed"


@pytest.mark.asyncio
@pytest.mark.parametrize("accept", [False, True])
async def test_resume_path_change_confirmed_before_switch(command_env, accept):
    from mewcode.commands.builtins import register_builtins
    from mewcode.commands.registry import CommandRegistry
    from test_builtins import Host, run

    env = command_env
    root = env.session_store.path.parent.parent.parent
    other = root / "other-project"
    other.mkdir()
    target = env.session_store.path
    env.conv.add("user", "旧任务")
    env.session_store.save_environment(capture_repository(other))
    env.session_store.new_session()
    env.conv.clear()
    env.conv.add("user", "当前任务")
    current = env.session_store.path
    before = current.read_bytes()
    tracker = env.context_tracker

    class ConfirmHost(Host):
        confirmations = 0

        async def confirm_resume(self, summary):
            self.confirmations += 1
            assert "仓库路径" in summary
            assert env.session_store.path == current
            assert env.context_tracker is tracker
            return accept

    host = ConfirmHost()
    registry = CommandRegistry()
    register_builtins(registry, env)
    await run(registry, host, f"/resume {target.stem}")
    assert host.confirmations == 1
    if accept:
        assert env.session_store.path == target
        assert env.conv.messages[0].content[0].text == "旧任务"
    else:
        assert env.session_store.path == current
        assert current.read_bytes() == before
        assert env.conv.messages[0].content == "当前任务"


@pytest.mark.asyncio
@pytest.mark.parametrize("large", [False, True])
async def test_resume_adds_one_local_report_without_model_request(
    command_env, large,
):
    from mewcode.commands.builtins import register_builtins
    from mewcode.commands.registry import CommandRegistry
    from mewcode.providers.base import ReminderBlock
    from test_builtins import Host, run

    env = command_env
    env.conv.add("user", "旧任务" + ("x" * 900000 if large else ""))
    target = env.session_store.path
    env.session_store.new_session()
    env.conv.clear()
    # 若恢复检查发起模型请求，此异常将导致命令不能正常完成。
    env.provider.scripts = [[AssertionError("恢复检查不应调用模型")]]
    registry = CommandRegistry()
    register_builtins(registry, env)
    host = Host()
    await run(registry, host, f"/resume {target.stem}")
    reminders = [
        block.text for msg in env.conv.messages
        if isinstance(msg.content, list)
        for block in msg.content if isinstance(block, ReminderBlock)
        and "<resume-check" in block.text
    ]
    assert len(reminders) == 1
    assert ET.fromstring(reminders[0]).find("environment").get("status") == (
        "unknown"
    )
    assert "缺少" in reminders[0]
    assert "已恢复会话" in host.shown[-1][1]


@pytest.mark.asyncio
async def test_checkpoint_does_not_write_into_switched_session(
    tmp_path, monkeypatch,
):
    import asyncio

    import mewcode.context.recovery as recovery

    store, conv = session(tmp_path)
    entered = asyncio.Event()
    release = asyncio.Event()
    to_thread = recovery.asyncio.to_thread

    async def paused_capture(function, *args, **kwargs):
        if function is recovery.capture_repository:
            entered.set()
            await release.wait()
        return await to_thread(function, *args, **kwargs)

    monkeypatch.setattr(recovery.asyncio, "to_thread", paused_capture)
    pending = asyncio.create_task(
        recovery.checkpoint_environment(store, tmp_path),
    )
    await entered.wait()
    store.new_session()
    conv.clear()
    conv.add("user", "新会话")
    before = store.path.read_bytes()
    release.set()
    with pytest.raises(ValueError, match="会话已变化"):
        await pending
    assert store.path.read_bytes() == before
    assert store.load_environment(store.path) is None


@pytest.mark.asyncio
async def test_child_resume_adds_environment_report_without_replaying_tools(
    tmp_path,
):
    from mewcode.subagent.archive import read_records, restore_handle
    from mewcode.subagent.runner import launch_fork, run_once
    from mewcode.providers.base import Done, ReminderBlock, TextDelta
    from test_subagent_context import persisted_deps

    deps, store, emitted = persisted_deps(tmp_path, scripts=[
        [TextDelta("原任务结束"), Done("end_turn", None)],
    ])
    handle = launch_fork("检查", deps)
    await run_once(handle)
    root = handle.session_store.path.parent
    record = read_records(root, store.session_id)[handle.agent_id]
    assert handle.session_store.load_environment(handle.session_store.path)
    before = handle.session_store.path.read_bytes()
    restored = await restore_handle(record, deps, store)
    assert restored.agent_id == handle.agent_id
    reminders = [
        block.text for msg in restored.conv.messages
        if isinstance(msg.content, list) for block in msg.content
        if isinstance(block, ReminderBlock) and "<resume-check" in block.text
    ]
    assert len(reminders) == 1
    assert any("恢复环境检查" in message for message in emitted)
    assert restored.session_store.path.read_bytes().startswith(before)
    assert restored.tool_count == handle.tool_count == 0
    assert deps.provider.scripts == []


def test_shared_evidence_snapshot_keeps_each_refs_file_scope(tmp_path):
    from mewcode.context.evidence import EvidenceStore
    from mewcode.providers.base import ToolCallDone
    from mewcode.tools.base import ToolResult

    first = tmp_path / "first.py"
    second = tmp_path / "second.py"
    first.write_text("first", encoding="utf-8")
    second.write_text("second", encoding="utf-8")
    store = EvidenceStore(tmp_path, "task", "main")
    snapshot = capture_repository(tmp_path, paths=[first])
    ref = store.record_tool_result(
        ToolCallDone("r", "read_file", {"path": str(first)}),
        ToolResult("first"), before=snapshot, after=snapshot,
    )
    shared = capture_repository(tmp_path, paths=[first, second])
    assert store.check_evidence(ref, tmp_path, current=shared) == "valid"
    first.unlink()
    changed = capture_repository(tmp_path, paths=[first, second])
    assert store.check_evidence(ref, tmp_path, current=changed) == "stale"
    assert store.check_evidence(
        ref, tmp_path, current=capture_repository(tmp_path),
    ) == "unknown"


@pytest.mark.asyncio
async def test_missing_evidence_report_preserves_record(tmp_path):
    from mewcode.context.recovery import (
        check_restored_state, inspect_environment,
    )
    from mewcode.context.runtime import StateTracker
    from mewcode.providers.base import ToolCallDone
    from mewcode.tools.base import ToolResult

    store, _ = session(tmp_path)
    tracker = StateTracker(tmp_path, store.session_id, "main")
    snap = capture_repository(tmp_path)
    ref = tracker.evidence_store.record_tool_result(
        ToolCallDone("r", "read_file", {}), ToolResult("old"),
        before=snap, after=snap,
    )
    tracker.state = tracker.state.model_copy(update={"evidence": (ref,)})
    evidence_path, = tracker.evidence_store.directory.glob("*.json")
    evidence_path.unlink()
    report = await inspect_environment(store, store.path, tmp_path)
    report = await check_restored_state(report, tracker, tmp_path)
    assert report.evidence == ((ref.id, "unavailable"),)
    assert tracker.state.evidence == (ref,)


@pytest.mark.asyncio
async def test_report_demotes_verified_item_after_late_file_change(repo):
    from mewcode import context as api
    from mewcode.context.recovery import (
        check_restored_state, inspect_environment,
    )
    from mewcode.context.runtime import StateTracker
    from mewcode.providers.base import ToolCallDone
    from mewcode.tools.base import ToolResult

    store, _ = session(repo)
    tracker = StateTracker(repo, store.session_id, "main")
    snap = capture_repository(repo)
    ref = tracker.evidence_store.record_tool_result(
        ToolCallDone("c", "run_command", {"command": "pytest"}),
        ToolResult("passed", exit_code=0), before=snap, after=snap,
    )
    tracker.state = api.apply_state_changes(
        tracker.state.model_copy(update={"evidence": (ref,)}),
        api.StateChanges(items=[api.WorkItem(
            id="test", text="测试", status="verified", evidence_ids=(ref.id,),
        )]), expected_revision=0, evidence_store=tracker.evidence_store,
        cwd=repo,
    )
    store.save_environment(snap)
    report = await inspect_environment(store, store.path, repo)
    (repo / "code.py").write_text("late change", encoding="utf-8")
    report = await check_restored_state(report, tracker, repo)
    assert report.evidence == ((ref.id, "stale"),)
    assert report.needs_verification == ("test",)
    assert tracker.state.items[0].status == "needs_verification"
