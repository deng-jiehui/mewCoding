"""Phase 12 T3：后台管理器 + agent/task_* 五件工具（AC 对照）。"""

from __future__ import annotations

import asyncio
import json
import threading
import pytest
from pathlib import Path

from mewcode.config import Config
from mewcode.conversation import Conversation
from mewcode.permission.rules import RuleSet
from mewcode.providers.base import Done, Provider, TextDelta
from mewcode.subagent.manager import BackgroundManager
from mewcode.subagent.model import AgentRole
from mewcode.subagent.runner import RunnerDeps
from mewcode.subagent.tool import (
    AgentTool,
    SendMessageTool,
    TaskGetTool,
    TaskListTool,
    TaskStopTool,
)
from mewcode.tools.base import Tool, ToolContext, ToolResult
from mewcode.tools.registry import ToolRegistry

pytestmark = pytest.mark.asyncio


class FakeProvider(Provider):
    def __init__(self, scripts=(), delay=0.0):
        self.scripts = list(scripts)
        self.delay = delay

    async def stream(self, messages, *, system=None, tools=None):
        for ev in self.scripts.pop(0) if self.scripts else [
            TextDelta("完成"), Done("x", {"input_tokens": 1,
                                        "output_tokens": 2})
        ]:
            if isinstance(ev, BaseException):
                raise ev
            if self.delay:
                await asyncio.sleep(self.delay)
            yield ev


class _T(Tool):
    def __init__(self, name):
        self.name = name

    async def run(self, ctx, **kw):
        return ToolResult("ok")


def _role(name="explore", **kw):
    base = dict(
        name=name, desc="d", source=Path("x.md"), layer="project",
        mtime=0.0,
    )
    base.update(kw)
    return AgentRole(**base)


def _env(tmp_path, *, scripts=(), delay=0.0, bg_enabled=True):
    cfg = Config(protocol="openai", model="m1", base_url="http://x",
                 api_key="k", enable_subagent_background=bg_enabled)
    reg = ToolRegistry()
    for n in ("read_file", "run_command", "agent", "skill"):
        reg.register(_T(n))
    conv = Conversation()
    conv.add("user", "历史一")
    ctx = ToolContext(
        cwd=tmp_path,
        subagent_active=threading.Event(),
        detach_event=threading.Event(),
    )
    deps = RunnerDeps(
        registry=reg, config=cfg, provider=FakeProvider(scripts, delay),
        provider_factory=lambda c: FakeProvider(scripts, delay),
        rules=RuleSet(), permission_ask=None, hooks=None,
        emit=lambda s: None, parent_ctx=ctx, parent_conv=conv,
    )
    mgr = BackgroundManager()
    roles = {"explore": _role()}
    agent = AgentTool(mgr, deps, roles)
    return mgr, deps, ctx, agent


class TestAgentTool:
    async def test_role_foreground_returns_text(self, tmp_path):
        """AC2：前台定义式 → tool_result = 终复文本 + usage。"""
        _, _, ctx, agent = _env(tmp_path)
        r = await agent.run(ctx, "任务", subagent_type="explore")
        assert not r.is_error and "完成" in r.content
        assert "usage:" in r.content

    async def test_unknown_type_error(self, tmp_path):
        """AC3：未知 subagent_type → 结构化错误 + 可用列表。"""
        _, _, ctx, agent = _env(tmp_path)
        r = await agent.run(ctx, "x", subagent_type="non-existent")
        assert r.is_error and "未知 subagent_type" in r.content
        assert "explore" in r.content

    async def test_fork_forced_background(self, tmp_path):
        """AC9：不传 type → 强制后台，立即 async_launched。"""
        mgr, _, ctx, agent = _env(tmp_path)
        r = await agent.run(ctx, "派生任务")
        data = json.loads(r.content)
        assert data["status"] == "async_launched"
        assert data["task_id"] == "t1"
        await mgr._tasks["t1"].task  # 收尾

    async def test_explicit_background(self, tmp_path):
        mgr, _, ctx, agent = _env(tmp_path)
        r = await agent.run(
            ctx, "x", subagent_type="explore", run_in_background=True
        )
        assert json.loads(r.content)["status"] == "async_launched"
        await mgr._tasks["t1"].task

    async def test_timeout_to_background(self, tmp_path):
        """AC10：前台超时 → timed_out_to_background。"""
        mgr, _, ctx, agent = _env(tmp_path, delay=0.5)
        r = await agent.run(
            ctx, "x", subagent_type="explore", timeout=0
        )
        data = json.loads(r.content)
        assert data["status"] == "timed_out_to_background"
        await mgr._tasks["t1"].task  # 后台仍在跑

    async def test_detach_to_background(self, tmp_path):
        """AC11：detach_event 置位 → detached_to_background。"""
        mgr, deps, ctx, agent = _env(tmp_path, delay=0.5)

        async def press():
            await asyncio.sleep(0.05)
            ctx.detach_event.set()

        asyncio.create_task(press())
        r = await agent.run(ctx, "x", subagent_type="explore", timeout=30)
        assert json.loads(r.content)["status"] == "detached_to_background"
        await mgr._tasks["t1"].task

    async def test_fork_calling_agent_blocked(self, tmp_path):
        """AC5：fork 子 agent 调 agent → 拦截。"""
        _, _, ctx, agent = _env(tmp_path)
        ctx.subagent_kind = "fork"
        r = await agent.run(ctx, "x", subagent_type="explore")
        assert r.is_error and "不能再启动 Agent" in r.content

    async def test_fork_marker_fallback(self, tmp_path):
        """AC19：仅 boilerplate 标记（kind 丢失）也拦截。"""
        _, _, ctx, agent = _env(tmp_path)
        ctx.fork_marker = True
        r = await agent.run(ctx, "x")
        assert r.is_error and "不能再启动 Agent" in r.content

    async def test_bg_disabled_fork_error(self, tmp_path):
        """AC18：enable_subagent_background=false → fork 结构化错误。"""
        _, _, ctx, agent = _env(tmp_path, bg_enabled=False)
        r = await agent.run(ctx, "x")  # fork 路径
        assert r.is_error and "被禁用" in r.content

    async def test_bg_disabled_explicit_error(self, tmp_path):
        _, _, ctx, agent = _env(tmp_path, bg_enabled=False)
        r = await agent.run(
            ctx, "x", subagent_type="explore", run_in_background=True
        )
        assert r.is_error and "被禁用" in r.content


class TestManagerAndTaskTools:
    async def test_notice_on_done(self, tmp_path):
        """AC12：后台完成 → notices 含 <task-notification>。"""
        mgr, deps, ctx, agent = _env(tmp_path)
        await agent.run(ctx, "x")
        await mgr._tasks["t1"].task
        assert mgr.notices
        assert "<task-notification>" in mgr.notices[0]
        assert "status: done" in mgr.notices[0]

    async def test_task_list_fields(self, tmp_path):
        """AC13：task_list → id/name/status/tool_count。"""
        mgr, _, ctx, agent = _env(tmp_path)
        await agent.run(ctx, "x")
        await mgr._tasks["t1"].task
        r = await TaskListTool(mgr).run(ctx)
        rows = json.loads(r.content)
        assert rows[0]["id"] == "t1" and rows[0]["name"] == "fork"
        assert rows[0]["status"] == "done"
        assert "tool_count" in rows[0]

    async def test_task_get_result(self, tmp_path):
        """AC14：task_get → 结果文本。"""
        mgr, _, ctx, agent = _env(tmp_path)
        await agent.run(ctx, "x")
        await mgr._tasks["t1"].task
        r = await TaskGetTool(mgr).run(ctx, "t1")
        assert "完成" in r.content

    async def test_task_stop_cancelled(self, tmp_path):
        """AC14：task_stop → status cancelled。"""
        mgr, _, ctx, agent = _env(tmp_path, delay=1.0)
        await agent.run(ctx, "x")
        r = await TaskStopTool(mgr).run(ctx, "t1")
        assert "正在取消" in r.content
        await asyncio.sleep(0.05)
        assert mgr._tasks["t1"].status == "cancelled"

    async def test_send_message_revives(self, tmp_path):
        """AC15：done 任务 send_message → 复活重跑 → 新 notification。"""
        mgr, deps, ctx, agent = _env(tmp_path, scripts=[
            [TextDelta("第一遍"), Done("x", None)],
            [TextDelta("第二遍"), Done("x", None)],
        ])
        deps.provider = FakeProvider(scripts=[
            [TextDelta("第一遍"), Done("x", None)],
            [TextDelta("第二遍"), Done("x", None)],
        ])
        await agent.run(ctx, "x")
        await mgr._tasks["t1"].task
        ok, msg = await mgr.send_message("t1", "继续")
        assert ok and mgr._tasks["t1"].status == "running"
        await mgr._tasks["t1"].task
        assert mgr._tasks["t1"].status == "done"
        assert len(mgr.notices) == 2  # 每轮完成都回流
        assert "第二遍" in mgr._tasks["t1"].result

    async def test_send_message_running_rejected(self, tmp_path):
        mgr, _, ctx, agent = _env(tmp_path, delay=1.0)
        await agent.run(ctx, "x")
        ok, msg = await mgr.send_message("t1", "x")
        assert not ok and "仍在运行" in msg
        mgr.stop("t1")
        await asyncio.sleep(0.05)

    async def test_exception_failed_notice(self, tmp_path):
        """AC20：子 agent 异常 → failed + notification。"""
        mgr, deps, ctx, agent = _env(tmp_path)
        deps.provider = FakeProvider([[RuntimeError("炸")]])
        await agent.run(ctx, "x")
        await mgr._tasks["t1"].task
        assert mgr._tasks["t1"].status == "failed"
        assert "status: failed" in mgr.notices[0]
        assert "异常" in mgr._tasks["t1"].result


async def test_foreground_cancel_before_adopt_joins_child(tmp_path, monkeypatch):
    manager, _, ctx, agent = _env(tmp_path, delay=10)
    started = asyncio.Event()
    children = []

    async def wait(context, task, timeout):
        children.append(task)
        started.set()
        await asyncio.Future()

    monkeypatch.setattr(agent, "_wait_foreground", wait)
    parent = asyncio.create_task(agent.run(ctx, "go", subagent_type="explore"))
    await started.wait()
    parent.cancel()
    with pytest.raises(asyncio.CancelledError):
        await parent
    assert children[0].done() and not manager.list()


async def test_stop_waits_for_cleanup_and_reports_pending(tmp_path, monkeypatch, caplog):
    manager, deps, ctx, agent = _env(tmp_path)
    ready, cleaning, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def stream(*args, **kwargs):
        try:
            ready.set()
            await asyncio.Future()
            yield Done("x", {})
        finally:
            cleaning.set()
            await release.wait()

    monkeypatch.setattr(deps.provider, "stream", stream)
    await agent.run(ctx, "go")
    await ready.wait()
    info = manager.get("t1")
    manager.stop(info.id)
    await cleaning.wait()
    try:
        assert info.status == "cancelling" and not info.task.done()
        assert not (await manager.send_message(info.id, "again"))[0]
        await manager.cancel_all(timeout=0)
        assert info.id in caplog.text and info.status == "cancelling"
    finally:
        release.set()
        await asyncio.gather(info.task, return_exceptions=True)
    assert info.status == "cancelled" and len(manager.notices) == 1


async def test_cancel_parent_wait_does_not_cancel_adopted_child(tmp_path):
    from mewcode.turn import TurnState

    manager, _, ctx, agent = _env(tmp_path, delay=10)
    ctx.turn = TurnState()
    await agent.run(ctx, "go", subagent_type="explore", timeout=0)
    child = manager.get("t1").task
    waiter = asyncio.create_task(ctx.turn.wait_for_delegates())
    await asyncio.sleep(0)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    assert not child.done() and not child.cancelling()
    await manager.cancel_all()
    assert child.done() and manager.get("t1").status == "cancelled"


async def test_failed_adoption_joins_foreground_child(tmp_path, monkeypatch):
    manager, _, ctx, agent = _env(tmp_path, delay=10)
    children = []

    def reject(task, *args):
        children.append(task)
        raise RuntimeError("adoption failed")

    monkeypatch.setattr(manager, "adopt", reject)
    with pytest.raises(RuntimeError, match="adoption failed"):
        await agent.run(ctx, "go", subagent_type="explore", timeout=0)
    assert children[0].done() and not manager.list()
