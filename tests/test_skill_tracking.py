"""Skill 版本及实际使用记录；只检查本地确定性行为。"""

import dataclasses
import asyncio
import json
import os
from pathlib import Path
import shutil
import sys

import pytest

from mewcode.skills.loader import load_body, parse_stub
from mewcode.config import Config
from mewcode.conversation import Conversation
from mewcode.memory.session import SessionStore
from mewcode.permission.engine import PermissionEngine
from mewcode.skills.manager import SkillManager
from mewcode.skills.tool import SkillTool
from mewcode.tools import default_registry
from mewcode.tools.base import ToolContext
from mewcode.providers.base import (
    Done, Provider, TextDelta, ToolCallDone, ToolResultBlock,
)
from mewcode.agent.loop import AgentLoop
from mewcode.agent.events import AgentDone
from mewcode.context.runtime import StateTracker
from mewcode.sysprompt.reminders import SkillReminder


def resource_tree(root):
    root.mkdir(parents=True)
    (root / "SKILL.md").write_text(
        "---\nname: sample\ndescription: sample\n"
        "prepare: scripts/prepare.py\n---\n正文 {{args}}\n",
        encoding="utf-8",
    )
    for name, content in {
        "references/index.md": "参考\n",
        "scripts/prepare.py": "print('prepared')\n",
        "scripts/probe.py": "print('probe')\n",
        "tools/echo.json": json.dumps({"parameters": {"type": "object"}}),
        "tools/echo.py": "print('echo')\n",
    }.items():
        path = root / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return root / "SKILL.md"


def load(entry):
    return load_body(parse_stub(entry, "builtin", {"run_command"}))


@pytest.mark.parametrize("relative", [
    "SKILL.md", "references/index.md", "scripts/prepare.py",
    "scripts/probe.py", "tools/echo.json", "tools/echo.py",
])
def test_version_covers_published_resources(tmp_path, relative):
    entry = resource_tree(tmp_path / "skill")
    original = load(entry)
    path = entry.parent / relative
    if relative.endswith(".json"):
        path.write_text('{"description": "changed"}', encoding="utf-8")
    else:
        path.write_text(
            path.read_text(encoding="utf-8") + "\n", encoding="utf-8",
        )
    changed = load(entry)
    assert original.content_hash != changed.content_hash
    assert len(original.content_hash) == 64
    assert original.resource_hashes != changed.resource_hashes


def test_version_ignores_location_dynamic_results_and_caches(tmp_path):
    entry = resource_tree(tmp_path / "first")
    original = load(entry)
    for relative in (
        "scripts/__pycache__/probe.pyc", "references/.cache/result.json",
        "scripts/evals/result.json", "report.md",
    ):
        path = entry.parent / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("dynamic", encoding="utf-8")
    assert load(entry).content_hash == original.content_hash
    assert dataclasses.replace(
        original, prepared_context="动态结果",
    ).content_hash == original.content_hash
    shutil.copytree(entry.parent, tmp_path / "second")
    relocated = load(tmp_path / "second/SKILL.md")
    assert relocated.content_hash == original.content_hash


def test_single_file_does_not_hash_neighbouring_skill(tmp_path):
    entry = tmp_path / "one.md"
    entry.write_text(
        "---\nname: one\ndescription: one\n---\n正文\n", encoding="utf-8",
    )
    first = load(entry)
    (tmp_path / "two.md").write_text("unrelated", encoding="utf-8")
    assert load(entry).content_hash == first.content_hash
    assert dict(first.resource_hashes).keys() == {"one.md"}


def test_unreadable_optional_script_does_not_remove_static_instructions(
    tmp_path, monkeypatch,
):
    entry = resource_tree(tmp_path / "skill")
    script = entry.parent / "scripts/prepare.py"
    read_bytes = Path.read_bytes

    def restricted(path):
        if path == script:
            raise PermissionError("cannot read optional preparation")
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", restricted)
    skill = load(entry)
    assert "正文" in skill.body
    assert dict(skill.resource_hashes)["scripts/prepare.py"] is None


def environment(tmp_path, *, mode="permissive"):
    task = tmp_path / "task"
    task.mkdir()
    entry = resource_tree(tmp_path / "installed/sample")
    registry = default_registry()
    known = {spec.name for spec in registry.specs()}
    store = SessionStore(task)
    conv = Conversation(listener=store)
    store.bind(conv)
    store.new_session(session_id="local")
    manager = SkillManager(
        registry, Config(
            protocol="openai", model="local",
            base_url="unused", api_key="unused",
        ), lambda _: None, conv,
        {"sample": parse_stub(entry, "builtin", known)}, [], known,
    )
    registry.register(SkillTool(manager))
    ctx = ToolContext(
        cwd=task, permission=PermissionEngine(task, mode=mode),
    )
    return manager, registry, ctx, store, entry


def records(store):
    return [
        row for line in store.path.read_text(encoding="utf-8").splitlines()
        if (row := json.loads(line)).get("t") == "skill"
    ]


async def test_actual_usage_and_preparation_are_saved_in_existing_jsonl(
    tmp_path,
):
    manager, registry, ctx, store, entry = environment(tmp_path)
    result = await registry.execute(
        ctx, "skill", {"name": "sample", "args": "任务"}, call_id="activate-1",
    )
    assert not result.is_error
    active = manager._active["sample"][0]
    assert active.activation_id
    assert not any(row["event"] == "reference" for row in records(store))
    result = await registry.execute(ctx, "read_file", {
        "path": str(entry.parent / "references/index.md"),
        "offset": 1, "limit": 1,
    }, call_id="read-1")
    assert not result.is_error
    result = await registry.execute(ctx, "echo", {}, call_id="script-1")
    assert not result.is_error
    rows = records(store)
    activation = next(r for r in rows if r["event"] == "activation")
    assert activation["origin"] == "tool"
    assert activation["arguments"] == "任务"
    assert activation["call_id"] == "activate-1"
    assert activation["content_hash"] == active.content_hash
    preparation = next(r for r in rows if r["event"] == "preparation")
    assert preparation["status"] == "available"
    assert preparation["result_ref"]["call_id"] == "activate-1"
    scripts = [r for r in rows if r["event"] == "script"]
    assert {r["resource"] for r in scripts} == {
        "scripts/prepare.py", "tools/echo.py",
    }
    assert all(r["started"] and r["status"] == "succeeded" for r in scripts)
    reference = next(r for r in rows if r["event"] == "reference")
    assert reference["call_id"] == "read-1"
    assert reference["offset"] == reference["limit"] == 1
    assert reference["resource_hash"] == dict(active.resource_hashes)[
        "references/index.md"
    ]
    assert reference["version_match"] is True
    assert "prepared" not in json.dumps(rows)
    messages, _, warnings = store.load_path(store.path)
    assert messages == [] and not warnings


async def test_reference_changed_after_activation_keeps_both_versions(
    tmp_path,
):
    manager, registry, ctx, store, entry = environment(tmp_path)
    first, _ = await manager.activate("sample", ctx=ctx)
    reference = entry.parent / "references/index.md"
    reference.write_text("更新后的参考", encoding="utf-8")
    await registry.execute(ctx, "read_file", {"path": str(reference)})
    row = next(r for r in records(store) if r["event"] == "reference")
    assert row["content_hash"] == first.content_hash
    assert row["version_match"] is False
    assert row["resource_hash"] != row["activation_resource_hash"]
    second, _ = await manager.activate("sample", ctx=ctx)
    assert first.content_hash != second.content_hash
    assert first.activation_id != second.activation_id
    manager.clear_active()
    count = len(records(store))
    await registry.execute(ctx, "read_file", {"path": str(reference)})
    assert len(records(store)) == count


async def test_denied_reference_is_an_attempt_not_a_read(tmp_path):
    manager, registry, ctx, store, entry = environment(tmp_path)
    await manager.activate("sample", ctx=ctx)
    ctx.permission.mode = "strict"
    result = await registry.execute(ctx, "read_file", {
        "path": str(entry.parent / "references/index.md"),
    })
    assert result.is_error
    row = next(r for r in records(store) if r["event"] == "reference")
    assert row["status"] == "failed" and not row["started"]
    assert row["resource_hash"] is None and row["version_match"] is None


async def test_failed_activation_and_missing_prepare_are_visible(tmp_path):
    manager, _, ctx, store, entry = environment(tmp_path)
    missing, _ = await manager.activate("absent", ctx=ctx)
    assert missing is None
    (entry.parent / "scripts/prepare.py").unlink()
    skill, _ = await manager.activate("sample", ctx=ctx)
    assert skill is not None
    rows = records(store)
    assert any(r["event"] == "activation" and r["status"] == "failed"
               for r in rows)
    assert any(r["event"] == "preparation" and r["status"] == "unavailable"
               for r in rows)
    assert not any(r["event"] == "script" for r in rows)


async def test_direct_command_and_opaque_shell_have_distinct_attribution(
    tmp_path,
):
    manager, registry, ctx, store, entry = environment(tmp_path)
    await manager.activate("sample", ctx=ctx)
    command = f'"{sys.executable}" "{entry.parent / "scripts/probe.py"}"'
    await registry.execute(ctx, "run_command", {"command": command})
    opaque = f'{command} && {command}'
    await registry.execute(ctx, "run_command", {"command": opaque})
    rows = records(store)
    assert any(r["event"] == "script" and r["resource"] == "scripts/probe.py"
               for r in rows)
    assert any(r["event"] == "command" and r["script_identity"] == "unknown"
               for r in rows)


class ReferenceProvider(Provider):
    def __init__(self, path):
        self.path = path

    async def stream(self, messages, *, system=None, tools=None):
        results = [
            block for message in messages if isinstance(message.content, list)
            for block in message.content if isinstance(block, ToolResultBlock)
        ]
        if not results:
            yield ToolCallDone("fork-read", "read_file", {
                "path": str(self.path),
            })
            yield Done("tool_use", None)
        else:
            assert not results[0].is_error
            yield TextDelta("本地 fork 完成")
            yield Done("end_turn", None)


async def test_skill_fork_records_in_child_session_and_links_parent(tmp_path):
    manager, registry, ctx, store, entry = environment(tmp_path)
    entry.write_text(entry.read_text(encoding="utf-8").replace(
        "description: sample",
        "description: sample\nmode: fork\n"
        "tools: [read_file, run_command, echo]",
    ), encoding="utf-8")
    manager.index["sample"] = parse_stub(
        entry, "builtin", {spec.name for spec in registry.specs()},
    )
    manager._provider_factory = lambda _: ReferenceProvider(
        entry.parent / "references/index.md",
    )
    def approve(tool, detail):
        future = asyncio.get_running_loop().create_future()
        future.set_result("y")
        return future

    ctx.permission_ask = approve
    skill, _ = await manager.activate("sample", ctx=ctx)
    result = await manager.run_fork(skill, "读取参考", ctx)
    assert "本地 fork 完成" in result
    assert not any(row["event"] == "reference" for row in records(store))
    fork = next(r for r in records(store) if r["event"] == "fork")
    assert fork["activation_id"] == skill.activation_id
    child_path = Path(fork["session_path"])
    assert child_path.is_file() and child_path != store.path
    child = [json.loads(line) for line in child_path.read_text(
        encoding="utf-8",
    ).splitlines()]
    reference = next(r for r in child if r.get("event") == "reference")
    assert reference["activation_id"] == skill.activation_id
    assert reference["call_id"] == "fork-read"
    assert reference["content_hash"] == skill.content_hash
    assert reference["parent_session_path"] == str(store.path)


async def test_cancelled_command_records_attempt_and_keeps_cancellation(
    tmp_path,
):
    manager, registry, ctx, store, entry = environment(tmp_path)
    await manager.activate("sample", ctx=ctx)
    from mewcode.tools.base import Tool

    started = asyncio.Event()

    class WaitingTool(Tool):
        name = "run_command"
        params_model = registry.get("run_command").params_model

        async def run(self, ctx, **kwargs):
            started.set()
            await asyncio.Event().wait()

    registry.register(WaitingTool())
    task = asyncio.create_task(registry.execute(ctx, "run_command", {
        "command": "opaque-wrapper", "timeout": 1,
    }))
    await asyncio.wait_for(started.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    row = next(r for r in records(store) if r["event"] == "command")
    assert row["status"] == "cancelled" and row["started"]
    assert row["exit_code"] is None


async def test_recording_failure_does_not_change_tool_result(tmp_path, caplog):
    manager, registry, ctx, store, entry = environment(tmp_path)

    def broken(row):
        raise OSError("local write failed")

    store.record_event = broken
    skill, _ = await manager.activate("sample", ctx=ctx)
    assert skill is not None
    result = await registry.execute(ctx, "read_file", {
        "path": str(entry.parent / "references/index.md"),
    })
    assert not result.is_error
    assert "Skill 使用记录写入失败" in caplog.text


class ActivationProvider(Provider):
    def __init__(self, path):
        self.path = path

    async def stream(self, messages, *, system=None, tools=None):
        results = {
            block.tool_use_id: block for message in messages
            if isinstance(message.content, list) for block in message.content
            if isinstance(block, ToolResultBlock)
        }
        if "activation" not in results:
            yield ToolCallDone("activation", "skill", {"name": "sample"})
        elif "reading" not in results:
            assert not results["activation"].is_error
            yield ToolCallDone(
                "reading", "read_file", {"path": str(self.path)},
            )
        else:
            assert not results["reading"].is_error
            yield TextDelta("完成")
        yield Done("local", None)


async def test_agent_loop_records_join_existing_evidence_by_call_id(tmp_path):
    manager, registry, ctx, store, entry = environment(tmp_path)
    conv = manager._conv
    conv.add("user", "本地激活并读参考")
    tracker = StateTracker(ctx.cwd, store.session_id, "main")
    loop = AgentLoop(
        ActivationProvider(entry.parent / "references/index.md"),
        registry, ctx,
        state_tracker=tracker, reminder=SkillReminder(manager),
    )
    events = [event async for event in loop.run(
        conv, system="local", tools=registry.specs(),
    )]
    assert events[-1] == AgentDone("completed")
    results = {
        block.tool_use_id: block for message in conv.messages
        if isinstance(message.content, list) for block in message.content
        if isinstance(block, ToolResultBlock)
    }
    for row in records(store):
        if row["event"] in {"activation", "reference", "preparation"}:
            record = tracker.evidence_store.read_evidence(
                results[row["call_id"]].evidence_id,
            )
            assert record.ref.call_id == row["call_id"]
    loaded, _, warnings = store.load_path(store.path)
    assert len(loaded) == len(conv.messages) and not warnings
    conv.replace_range(0, len(conv.messages), loaded)
    assert any(r["event"] == "reference" for r in records(store))


async def test_same_version_reactivation_has_unique_identity(tmp_path):
    manager, _, ctx, store, _ = environment(tmp_path)
    first, _ = await manager.activate("sample", ctx=ctx)
    second, _ = await manager.activate("sample", ctx=ctx)
    assert first.content_hash == second.content_hash
    assert first.activation_id != second.activation_id
    assert len(ctx.tool_observers) == 1
    assert len([r for r in records(store) if r["event"] == "script"]) == 2


async def test_slash_activation_origin_and_snapshot_are_saved(tmp_path):
    from mewcode.commands.base import CommandEnv
    from mewcode.tui.app import _skill_command

    manager, _, ctx, store, _ = environment(tmp_path)
    env = CommandEnv(
        conv=manager._conv, compactor=None, provider=None, config=None,
        skill_manager=manager, tool_ctx=ctx,
    )

    class Host:
        async def send_prompt(self, text):
            pass

    await _skill_command(env, "sample")(Host(), "参数")
    activation = next(r for r in records(store) if r["event"] == "activation")
    assert activation["origin"] == "slash"
    assert activation["arguments"] == "参数"
    assert activation["call_id"] is None
    preparation = next(
        r for r in records(store) if r["event"] == "preparation"
    )
    active = manager._active["sample"][0]
    assert preparation["snapshot"] == active.prepared_context


async def test_reactivation_refreshes_metadata_even_if_mtime_is_preserved(
    tmp_path,
):
    manager, _, ctx, _, entry = environment(tmp_path)
    first, _ = await manager.activate("sample", ctx=ctx)
    timestamp = entry.stat().st_mtime
    entry.write_text(entry.read_text(encoding="utf-8").replace(
        "description: sample", "description: revised",
    ), encoding="utf-8")
    os.utime(entry, (timestamp, timestamp))
    second, _ = await manager.activate("sample", ctx=ctx)
    assert second.stub.desc == "revised"
    assert first.content_hash != second.content_hash


async def test_clear_record_stays_in_original_session(tmp_path, monkeypatch):
    from mewcode.commands.base import CommandEnv
    from mewcode.commands.builtins import register_builtins
    from mewcode.commands.registry import CommandRegistry
    from mewcode.compaction import Compactor

    manager, registry, ctx, store, _ = environment(tmp_path)
    await manager.activate("sample", ctx=ctx)
    original_path = store.path
    monkeypatch.chdir(ctx.cwd)
    env = CommandEnv(
        conv=manager._conv, config=manager._config,
        provider=None, compactor=Compactor(ctx.cwd, "openai", 200000, 8192),
        skill_manager=manager, tool_ctx=ctx, session_store=store,
        registry=registry,
    )

    class Host:
        def show(self, *args):
            pass

    commands = CommandRegistry()
    register_builtins(commands, env)
    await commands.lookup("clear").handler(Host(), "")
    original = [json.loads(line) for line in original_path.read_text(
        encoding="utf-8",
    ).splitlines()]
    assert any(r.get("event") == "clear" for r in original)
    assert store.path != original_path
    assert not records(store)
