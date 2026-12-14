"""Phase 12 T4：/tasks、NoticeReminder、hook agent_runner、skill fork 底座。"""

from __future__ import annotations

import asyncio
import pytest
from pathlib import Path
from unittest.mock import AsyncMock

from mewcode.commands.base import CommandEnv
from mewcode.commands.builtins import register_builtins
from mewcode.commands.registry import CommandRegistry
from mewcode.config import Config
from mewcode.conversation import Conversation
from mewcode.hooks.engine import HookEngine
from mewcode.permission.rules import RuleSet
from mewcode.providers.base import Done, Provider, TextDelta
from mewcode.subagent.manager import BackgroundManager
from mewcode.subagent.runner import RunnerDeps, launch_fork
from mewcode.sysprompt.reminders import NoticeReminder
from mewcode.tools.base import Tool, ToolContext, ToolResult
from mewcode.tools.registry import ToolRegistry

pytestmark = pytest.mark.asyncio


class _Host:
    def __init__(self):
        self.lines = []
        self.prompts = []

    def show(self, text, level="info"):
        self.lines.append(text)

    async def send_prompt(self, text):
        self.prompts.append(text)

    def set_plan(self, on): ...
    def status_info(self): return {}
    def refresh_toolbar(self): ...
    def quit(self): ...


class FakeProvider(Provider):
    def __init__(self, scripts=()):
        self.scripts = list(scripts)

    async def stream(self, messages, *, system=None, tools=None):
        for ev in self.scripts.pop(0) if self.scripts else [
            TextDelta("ok"), Done("x", None)
        ]:
            yield ev


class _T(Tool):
    def __init__(self, name):
        self.name = name

    async def run(self, ctx, **kw):
        return ToolResult("ok")


def _deps(tmp_path, scripts=()):
    cfg = Config(protocol="openai", model="m1", base_url="http://x",
                 api_key="k")
    reg = ToolRegistry()
    reg.register(_T("read_file"))
    conv = Conversation()
    deps = RunnerDeps(
        registry=reg, config=cfg, provider=FakeProvider(scripts),
        provider_factory=lambda c: FakeProvider(scripts),
        rules=RuleSet(), permission_ask=None, hooks=None,
        emit=lambda s: None,
        parent_ctx=ToolContext(cwd=tmp_path), parent_conv=conv,
    )
    return deps


class TestTasksCommand:
    async def test_list_and_detail(self, tmp_path):
        mgr = BackgroundManager()
        deps = _deps(tmp_path)
        mgr.spawn(launch_fork("任务甲", deps), "fork", "任务甲")
        await mgr._tasks["t1"].task

        env = CommandEnv(
            conv=Conversation(), compactor=AsyncMock(), provider=None,
            config=None, task_manager=mgr,
        )
        reg = CommandRegistry()
        register_builtins(reg, env)
        host = _Host()
        await reg.lookup("tasks").handler(host, "")
        assert any("t1" in ln and "done" in ln for ln in host.lines)
        await reg.lookup("tasks").handler(host, "t1")
        assert any("ok" in ln for ln in host.lines)

    async def test_empty(self, tmp_path):
        env = CommandEnv(
            conv=Conversation(), compactor=AsyncMock(), provider=None,
            config=None, task_manager=BackgroundManager(),
        )
        reg = CommandRegistry()
        register_builtins(reg, env)
        host = _Host()
        await reg.lookup("tasks").handler(host, "")
        assert "没有后台任务" in host.lines[0]


class TestNoticeReminder:
    async def test_inject_and_clear(self):
        mgr = BackgroundManager()
        mgr.notices.append("<task-notification>x</task-notification>")
        r = NoticeReminder(mgr)
        assert "<task-notification>" in r.reminder_for(1)
        assert r.reminder_for(2) is None  # 消费即清

    async def test_empty_none(self):
        assert NoticeReminder(BackgroundManager()).reminder_for(1) is None


class TestHookAgentRunner:
    async def test_agent_action_dispatches(self, tmp_path):
        """hook agent 动作 → agent_runner 被调（走 fork 后台）。"""
        (tmp_path / "h.yaml").write_text(
            "hooks:\n"
            "  - event: user_message\n"
            "    action:\n"
            "      type: agent\n"
            '      prompt: "跟进 {{text}}"\n',
            encoding="utf-8",
        )
        deps = _deps(tmp_path)
        mgr = BackgroundManager()
        spawned = []

        def runner(p):
            spawned.append(p)
            mgr.spawn(launch_fork(p, deps), "hook", p)

        eng = HookEngine(
            [tmp_path / "h.yaml"], log=lambda s: None,
            agent_runner=runner,
        )
        await eng.fire("user_message", {"text": "你好"})
        assert spawned == ["跟进 你好"]
        info = mgr._tasks["t1"]
        assert info.kind == "hook"
        await info.task

    async def test_no_runner_logs_only(self, tmp_path):
        logs = []
        (tmp_path / "h.yaml").write_text(
            "hooks:\n"
            "  - event: user_message\n"
            "    action:\n"
            "      type: agent\n"
            '      prompt: "x"\n',
            encoding="utf-8",
        )
        eng = HookEngine([tmp_path / "h.yaml"], log=logs.append)
        await eng.fire("user_message", {"text": "y"})
        assert any("未配置执行器" in l for l in logs)


class TestSkillForkBase:
    async def test_skill_fork_uses_launch_fork(self, tmp_path):
        """AC17：skill fork 走 subagent 底座（launch_fork 路径冒烟）。"""
        deps = _deps(tmp_path, scripts=[[TextDelta("SOP结果"),
                                        Done("x", None)]])
        deps.parent_conv.add("user", "上文")
        from mewcode.subagent.runner import run_once
        h = launch_fork("渲染后SOP", deps)
        result = await run_once(h)
        assert "SOP结果" in result.output
        # 种子含父历史 + prompt 注入在 assistant 回复之前
        assert h.conv.messages[1].content == "渲染后SOP"
