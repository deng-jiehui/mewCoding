import asyncio
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from mewcode.agent.events import AgentDone, VerificationOut
from mewcode.agent.loop import AgentLoop
from mewcode.config import Config
from mewcode.conversation import Conversation
from mewcode.evaluation import regression
from mewcode.evaluation.artifacts import file_diff, timeline, tool_records
from mewcode.evaluation.importer import import_batch
from mewcode.evaluation.store import EvaluationStore
from mewcode.memory.session import SessionStore
from mewcode.permission.rules import RuleSet
from mewcode.permission.workspace import is_trusted_workspace
from mewcode.providers.base import Done, TextDelta, ToolCallDone
from mewcode.subagent.manager import BackgroundManager
from mewcode.subagent.model import AgentRole
from mewcode.subagent.runner import RunnerDeps
from mewcode.subagent.tool import AgentTool
from mewcode.tools import ToolContext, ToolResult, default_registry
from mewcode.tools.base import Tool
from mewcode.tools.command import RunCommandParams
from mewcode.tools.process import _linked_git_dir, run_process, run_shell
from mewcode.turn import MAX_SNAPSHOT_BYTES, PlanStep, TurnState


class StubProvider:
    def __init__(self, rounds):
        self.rounds = iter(rounds)

    async def stream(self, *args, **kwargs):
        for event in next(self.rounds):
            yield event


async def drive(loop):
    conv = Conversation()
    conv.add("user", "test")
    return [event async for event in loop.run(conv, system="", tools=[])]


@pytest.mark.parametrize("reason", ["length", "max_tokens", "model_context_window_exceeded"])
async def test_truncated_responses_never_execute_pending_tool(tmp_path, reason):
    provider = StubProvider([[
        TextDelta("partial"),
        ToolCallDone("cut", "write_file", {"path": "unexpected", "content": "data"}),
        Done(reason, None),
    ]])
    events = await drive(AgentLoop(provider, default_registry(), ToolContext(tmp_path)))
    assert events[-1] == AgentDone("truncated")
    assert not (tmp_path / "unexpected").exists()


@pytest.mark.parametrize(("result", "expected", "stop"), [
    (ToolResult("ok", exit_code=0, executed=True), "passed", "completed"),
    (ToolResult("failed", exit_code=2, executed=True), "failed", "verification_failed"),
    (ToolResult("权限拒绝", is_error=True), "skipped", "verification_skipped"),
    (ToolResult("timeout", is_error=True, executed=True), "failed", "verification_failed"),
    (None, "cancelled", "cancelled"),
])
async def test_validation_uses_tool_execution_evidence(tmp_path, result, expected, stop):
    class VerificationTool(Tool):
        name = "run_command"
        params_model = RunCommandParams

        async def run(self, ctx, command, timeout):
            assert command == "configured test"
            if result is None:
                raise asyncio.CancelledError
            return result

    registry = default_registry()
    registry.register(VerificationTool())
    provider = StubProvider([
        [ToolCallDone("edit", "write_file", {"path": "out", "content": "x"}), Done("tool_calls", None)],
        [Done("stop", None)],
    ])
    context = ToolContext(tmp_path, turn=TurnState())
    loop = AgentLoop(provider, registry, context, verification_commands=("configured test",))
    events = await drive(loop)
    checks = [event for event in events if isinstance(event, VerificationOut)]
    assert len(checks) == 1 and checks[0].status == expected
    assert context.turn.verification == checks
    assert events[-1] == AgentDone(stop)


@pytest.mark.skipif(os.name != "posix", reason="验证 POSIX 进程组清理")
@pytest.mark.parametrize("cancel", [True, False])
async def test_process_tree_is_stopped(tmp_path, cancel):
    child = "from pathlib import Path; import time; time.sleep(0.8); Path('late').touch()"
    parent = (
        "from pathlib import Path; import subprocess, sys; "
        f"p = subprocess.Popen([sys.executable, '-c', {child!r}]); "
        "Path('started').touch(); p.wait()"
    )
    task = asyncio.create_task(run_process(
        [sys.executable, "-c", parent], tmp_path, 3 if cancel else 0.35, isolated=False,
    ))

    async def started():
        while not (tmp_path / "started").is_file():
            await asyncio.sleep(0.01)

    await asyncio.wait_for(started(), 3)
    if cancel:
        task.cancel()
    with pytest.raises(asyncio.CancelledError if cancel else asyncio.TimeoutError):
        await task
    await asyncio.sleep(0.9)
    assert not (tmp_path / "late").exists()


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS Seatbelt 实际运行验证")
async def test_macos_shell_isolates_files_network_and_credentials(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    connected = asyncio.Event()

    async def accept(reader, writer):
        connected.set()
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(accept, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    monkeypatch.setenv("MEWCODE_TEST_CREDENTIAL", "test-value")
    async with server:
        output = await run_shell(
            "printf ok > result; [ -z \"$MEWCODE_TEST_CREDENTIAL\" ] || exit 30; "
            "if printf blocked > ../outside; then exit 31; fi; "
            f"if /usr/bin/nc -z -G 1 127.0.0.1 {shlex.quote(str(port))}; then exit 32; fi",
            workspace, 5, isolated=True,
        )
    assert output.exit_code == 0, output
    assert (workspace / "result").read_text() == "ok"
    assert not (tmp_path / "outside").exists()
    assert not connected.is_set()


async def test_turn_history_roundtrip_and_conflict_safe_undo(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    ctx = ToolContext(workspace, turn=TurnState())
    registry = default_registry()
    source = workspace / "existing.txt"
    source.write_text("user work\n", encoding="utf-8")
    for name, args in [
        ("write_file", {"path": "new.txt", "content": "new\n"}),
        ("edit_file", {"path": "existing.txt", "old_string": "user work", "new_string": "first"}),
        ("edit_file", {"path": "existing.txt", "old_string": "first", "new_string": "last"}),
        ("update_plan", {"steps": [{"text": "review", "status": "pending"}]}),
    ]:
        assert not (await registry.execute(ctx, name, args)).is_error
    store = SessionStore(workspace, state_home=tmp_path / "profile")
    session = store.new_session()
    store.save_turn(ctx.turn)
    [saved] = SessionStore(workspace, state_home=tmp_path / "profile").turns(session)
    assert "-user work" in saved.diff()
    assert "+last" in saved.diff() and "[待办] review" in saved.plan_text()
    source.write_text("later work\n", encoding="utf-8")
    with pytest.raises(ValueError, match="发生变化"):
        saved.undo(workspace)
    assert (workspace / "new.txt").exists()
    source.write_text("last\n", encoding="utf-8")
    assert saved.undo(workspace) == 2
    assert source.read_text(encoding="utf-8") == "user work\n"
    assert not (workspace / "new.txt").exists()


def test_workspace_trust_comes_from_user_profile(tmp_path):
    home, workspace = tmp_path / "home", tmp_path / "work"
    workspace.mkdir()
    (workspace / ".mewcode").mkdir()
    (workspace / ".mewcode/trusted-workspaces.yaml").write_text(
        f"workspaces: [{workspace.as_posix()}]", encoding="utf-8"
    )
    assert not is_trusted_workspace(workspace, home)
    (home / ".mewcode").mkdir(parents=True)
    (home / ".mewcode/trusted-workspaces.yaml").write_text(
        f"workspaces: ['{workspace.as_posix()}']", encoding="utf-8"
    )
    assert is_trusted_workspace(workspace, home)


@pytest.fixture
def repository(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "original.txt").write_text("baseline\n", encoding="utf-8")

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root, text=True).strip()

    git("init", "-q")
    git("add", "original.txt")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "Fixture")
    return root, git


@pytest.mark.parametrize(("code", "reason", "expected"), [
    (2, None, "error"),
    (None, None, "interrupted"),
    (0, "completed", "completed"),
])
def test_regression_only_passes_normal_runs_and_exports_console_artifacts(
    repository, tmp_path, monkeypatch, code, reason, expected,
):
    root, git = repository
    revision = git("rev-parse", "HEAD")
    manifest = tmp_path / "archive"
    manifest.mkdir()
    monkeypatch.setenv("MEWCODE_COMMAND_SANDBOX", "off")

    def run_agent(command, workspace, artifact, timeout):
        events = []
        if code == 0:
            (workspace / " answer.txt").write_text("fixture\n", encoding="utf-8")
            events = [
                {"kind": "ToolCallStart", "id": "a", "name": "write_file"},
                {"kind": "ToolCallEnd", "id": "a", "name": "write_file", "result": {"content": "done"}},
                {"kind": "TextOut", "text": "answer"},
                {"kind": "done", "reason": reason},
            ]
        (artifact / "events.jsonl").write_text(
            "".join(json.dumps(event) + "\n" for event in events) + ("{" if code is None else ""),
            encoding="utf-8",
        )
        return code

    monkeypatch.setattr(regression, "_run_agent", run_agent)
    row = regression._run_case(root, {
        "case_id": "fixture", "revision": revision, "prompt": "write a fixture", "checks": ["exit 0"],
    }, tmp_path / "config.yaml", manifest, 5)
    assert row["checks_passed"]
    assert row["accepted"] is (code == 0)
    assert row["agent_exit_code"] == code and row["execution_status"] == expected
    (manifest / "results.json").write_text(json.dumps([row]), encoding="utf-8")
    db = EvaluationStore(tmp_path / "database")
    batch = import_batch(db, manifest)
    assert db.runs(batch["batch_id"])[0]["status"] == expected
    if code == 0:
        directory = manifest / "fixture"
        assert [record["phase"] for record in tool_records(directory)] == ["begin", "finish"]
        rows = timeline(directory, stream="events")["rows"]
        assert any(record["data"].get("type") == "TextBlock" for record in rows)
        [diff] = file_diff({"directory": directory, "raw": row})
        assert diff["path"] == " answer.txt" and "+fixture" in diff["diff"]


def test_console_reads_older_headless_archives(tmp_path):
    (tmp_path / "diff.patch").write_text("+old result\n", encoding="utf-8")
    (tmp_path / "events.jsonl").write_text(
        '{"kind":"ToolCallStart","id":"a","name":"read_file"}\n', encoding="utf-8",
    )
    assert [row["name"] for row in tool_records(tmp_path)] == ["read_file"]
    assert file_diff({"directory": tmp_path})[0]["diff"] == "+old result\n"


def test_linked_git_dir_checks_registration(repository, tmp_path):
    root, git = repository
    linked = tmp_path / "checkout"
    git("worktree", "add", "--detach", str(linked))
    assert _linked_git_dir(linked.resolve()) == (root / ".git").resolve()
    unrelated = tmp_path / "unregistered"
    unrelated.mkdir()
    (unrelated / ".git").write_bytes((linked / ".git").read_bytes())
    assert _linked_git_dir(unrelated.resolve()) is None


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS Seatbelt 冒烟")
async def test_macos_linked_worktree_git_commands(repository, tmp_path):
    root, git = repository
    linked = tmp_path / "checkout"
    git("worktree", "add", "--detach", str(linked))
    (linked / "original.txt").write_text("edited\n", encoding="utf-8")
    result = await run_shell("git status --short && git diff", linked, 5, isolated=True)
    assert result.exit_code == 0 and "original.txt" in result.stdout and "+edited" in result.stdout
    config = await run_shell("git config --local --add mewcode.fixture on", linked, 5, isolated=True)
    assert config.exit_code != 0
    assert "mewcode" not in (root / ".git/config").read_text(encoding="utf-8")


@pytest.mark.parametrize("background", [False, True])
async def test_parent_verifies_and_can_undo_delegated_file_writes(tmp_path, background):
    class DelegatingProvider:
        async def stream(self, messages, **kwargs):
            if len(messages) == 1 and messages[0].content == "test":
                yield ToolCallDone("main", "agent", {
                    "prompt": "write delegated file", "subagent_type": "worker",
                    "run_in_background": background,
                })
                yield Done("tool_calls", None)
            elif len(messages) == 1:
                await asyncio.sleep(0.01)
                yield ToolCallDone("delegate", "write_file", {"path": "delegated.txt", "content": "done"})
                yield Done("tool_calls", None)
            else:
                yield Done("stop", None)

    class VerificationTool(Tool):
        name = "run_command"
        params_model = RunCommandParams

        async def run(self, ctx, command, timeout):
            assert (ctx.cwd / "delegated.txt").read_text(encoding="utf-8") == "done"
            return ToolResult("check failed", exit_code=1, executed=True)

    provider = DelegatingProvider()
    registry = default_registry()
    registry.register(VerificationTool())
    config = Config("openai", "fixture", "https://model.invalid", "fixture")
    turn = TurnState()
    context = ToolContext(tmp_path, turn=turn)
    deps = RunnerDeps(registry, config, provider, lambda _: provider, RuleSet(), None, None,
                      lambda _: None, context, Conversation())
    role = AgentRole("worker", "fixture", tmp_path / "role.md", "user", 0,
                     permission_mode="permissive")
    registry.register(AgentTool(BackgroundManager(), deps, {"worker": role}))
    loop = AgentLoop(provider, registry, context, verification_commands=("check",))
    events = await drive(loop)
    assert events[-1] == AgentDone("verification_failed")
    assert [check.status for check in turn.verification] == ["failed"]
    assert [change.path for change in turn.changes] == ["delegated.txt"]
    assert turn.undo(tmp_path) == 1
    assert not (tmp_path / "delegated.txt").exists()


async def test_cleared_plan_stays_empty_after_resume(tmp_path):
    store = SessionStore(tmp_path, state_home=tmp_path / "profile")
    ident = store.new_session()
    before = TurnState(plan=[PlanStep(text="old", status="pending")])
    store.save_turn(before)
    reset = TurnState(plan=list(before.plan))
    registry = default_registry()
    result = await registry.execute(ToolContext(tmp_path, turn=reset), "update_plan", {"steps": []})
    assert not result.is_error
    store.save_turn(reset)
    assert SessionStore(tmp_path, state_home=tmp_path / "profile").turns(ident)[-1].plan == []


async def test_oversized_edit_invalidates_previous_snapshot_only(tmp_path):
    registry = default_registry()
    turn = TurnState()
    ctx = ToolContext(tmp_path, turn=turn)
    for name, content in [
        ("grows.txt", "first"), ("independent.txt", "small"),
        ("grows.txt", "x" * (MAX_SNAPSHOT_BYTES + 1)),
    ]:
        result = await registry.execute(ctx, "write_file", {"path": name, "content": content})
        assert not result.is_error, result.content
    assert [item.path for item in turn.changes] == ["independent.txt"]
    assert [item.path for item in turn.omitted] == ["grows.txt"]
    assert turn.undo(tmp_path) == 1
    assert (tmp_path / "grows.txt").is_file()
    assert not (tmp_path / "independent.txt").exists()
