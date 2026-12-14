"""SubAgent 模型可见工具：agent 统一入口 + task_list/get/stop/send_message。

agent 工具分流定义式（subagent_type 给出）与 Fork 式（缺省，强制后台）。
Fork 子 Agent 列表里保留本工具但调用被 subagent_kind 拦截（双防线）。
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from mewcode.subagent.manager import BackgroundManager
from mewcode.subagent.runner import (
    RunnerDeps,
    SubAgentHandle,
    launch_fork,
    launch_role,
    run_once,
)
from mewcode.tools.base import Tool, ToolContext, ToolResult

if TYPE_CHECKING:
    from mewcode.subagent.model import AgentRole

_DEFAULT_TIMEOUT = 120  # 前台转后台的默认等待秒数


class _AgentParams(BaseModel):
    prompt: str = Field(description="委派给子 Agent 的任务描述")
    subagent_type: str | None = Field(
        default=None,
        description="角色名；缺省 = Fork 式（继承当前对话，强制后台）",
    )
    run_in_background: bool = Field(
        default=False, description="立即后台执行，不等待结果",
    )
    timeout: int = Field(
        default=_DEFAULT_TIMEOUT, description="前台等待秒数，超时自动转后台",
    )


class _TaskIdParams(BaseModel):
    task_id: str


class _SendParams(BaseModel):
    name: str = Field(description="任务 id（tN）或角色名")
    message: str = Field(description="追加给该子 Agent 的新指令")


def _usage_line(usage: dict) -> str:
    return (
        f"\n\n---\nusage: input={usage.get('input', 0)}"
        f" output={usage.get('output', 0)}"
        f" cache_read={usage.get('cache_read', 0)}"
    )


class AgentTool(Tool):
    name = "agent"
    description = (
        "委派子任务给独立子 Agent。subagent_type 指定预定义角色（定义式）；"
        "缺省为 Fork 式继承当前对话上下文（强制后台执行）。"
        "前台调用等待结果返回，超时/ESC 自动转后台。"
    )
    is_system_tool = True
    sandbox_path_param = None
    params_model = _AgentParams
    # 前台等待时限由 _wait_foreground 控制，避免 registry 的默认 60 秒抢先取消。
    timeout = None

    def __init__(
        self,
        manager: BackgroundManager,
        deps: RunnerDeps,
        roles: "dict[str, AgentRole]",
    ) -> None:
        self._mgr = manager
        self._deps = deps
        self._roles = roles

    async def run(
        self,
        ctx: ToolContext,
        prompt: str,
        subagent_type: str | None = None,
        run_in_background: bool = False,
        timeout: int = _DEFAULT_TIMEOUT,
    ) -> ToolResult:
        # 嵌套拦截：QuerySource（ctx 标记）+ boilerplate 兜底（AC5/AC19）
        if ctx.subagent_kind == "fork" or ctx.fork_marker:
            return ToolResult(
                "Fork 子 Agent 不能再启动 Agent", is_error=True
            )
        if ctx.detach_event:
            ctx.detach_event.clear()

        if subagent_type is None:
            # Fork 式：强制后台
            if not self._deps.config.enable_subagent_background:
                return ToolResult(
                    "后台执行被禁用（enable_subagent_background=false），"
                    "Fork 路径不可用",
                    is_error=True,
                )
            h = launch_fork(prompt, self._deps)
            info = self._mgr.spawn(h, "fork", prompt)
            return ToolResult(
                json.dumps(
                    {"task_id": info.id, "status": "async_launched"},
                    ensure_ascii=False,
                )
            )

        # 定义式
        role = self._roles.get(subagent_type.strip().lower())
        if role is None:
            avail = ", ".join(sorted(self._roles)) or "（无）"
            return ToolResult(
                f"未知 subagent_type: {subagent_type}。可用: {avail}",
                is_error=True,
            )
        if run_in_background and not self._deps.config.enable_subagent_background:
            return ToolResult("后台执行被禁用（enable_subagent_background=false）", is_error=True)
        try:
            h = await launch_role(role, prompt, self._deps)
        except ValueError as e:
            return ToolResult(str(e), is_error=True)

        if run_in_background:
            info = self._mgr.spawn(h, "role", prompt)
            return ToolResult(
                json.dumps(
                    {"task_id": info.id, "status": "async_launched"},
                    ensure_ascii=False,
                )
            )

        # 前台等待超时或 ESC → 同步移交给后台管理器
        task = asyncio.create_task(run_once(h))
        try:
            outcome = await self._wait_foreground(ctx, task, float(timeout))
            if outcome == "done":
                result = task.result()
                return ToolResult(
                    result.text + _usage_line(result.usage), is_error=result.status != "completed",
                )
            info = self._mgr.adopt(task, h, "role", prompt)
        except (asyncio.CancelledError, Exception):
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if h.worktree is not None:
                self._deps.emit(f"子 Agent 已中断，worktree: {h.worktree}")
            raise
        status = (
            "timed_out_to_background" if outcome == "timeout"
            else "detached_to_background"
        )
        return ToolResult(
            json.dumps(
                {"task_id": info.id, "status": status}, ensure_ascii=False
            )
        )

    async def _wait_foreground(
        self, ctx: ToolContext, task: "asyncio.Task", timeout: float
    ) -> str:
        """轮询等待：done | timeout | detach（ESC 置位）。"""
        active = ctx.subagent_active
        detach = ctx.detach_event
        if active:
            active.set()
        try:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + timeout
            while True:
                if detach and detach.is_set():
                    return "detach"
                remaining = deadline - loop.time()
                if remaining <= 0:
                    return "timeout"
                done, _ = await asyncio.wait(
                    {task}, timeout=min(0.1, remaining)
                )
                if done:
                    return "done"
        finally:
            if active:
                active.clear()


class TaskListTool(Tool):
    name = "task_list"
    description = "列出当前后台子 Agent 任务（id/name/status/tool_count）。"
    is_system_tool = True
    sandbox_path_param = None

    def __init__(self, manager: BackgroundManager) -> None:
        self._mgr = manager

    async def run(self, ctx: ToolContext) -> ToolResult:
        rows = [
            {
                "id": t.id, "name": t.name, "status": t.status,
                "tool_count": t.tool_count, "stop_reason": t.stop_reason,
            }
            for t in self._mgr.list()
        ]
        return ToolResult(json.dumps(rows, ensure_ascii=False, indent=2))


class TaskGetTool(Tool):
    name = "task_get"
    description = "获取后台任务结果（task_id → result 或当前状态）。"
    is_system_tool = True
    sandbox_path_param = None
    params_model = _TaskIdParams

    def __init__(self, manager: BackgroundManager) -> None:
        self._mgr = manager

    async def run(self, ctx: ToolContext, task_id: str) -> ToolResult:
        info = self._mgr.get(task_id)
        if info is None:
            return ToolResult(f"未知任务 {task_id}", is_error=True)
        if info.status == "running":
            return ToolResult(f"任务 {task_id} 仍在运行")
        if info.status == "cancelling":
            return ToolResult(f"任务 {task_id} 正在取消")
        return ToolResult(
            (info.result or info.error or "(无结果)") + _usage_line(info.usage),
            is_error=info.status in ("failed", "cancelled"),
        )


class TaskStopTool(Tool):
    name = "task_stop"
    description = "取消一个正在运行的后台任务。"
    is_system_tool = True
    sandbox_path_param = None
    params_model = _TaskIdParams

    def __init__(self, manager: BackgroundManager) -> None:
        self._mgr = manager

    async def run(self, ctx: ToolContext, task_id: str) -> ToolResult:
        return ToolResult(self._mgr.stop(task_id))


class SendMessageTool(Tool):
    name = "send_message"
    description = (
        "给仍存活的后台子 Agent 追加新指令并让其重新执行；"
        "结果将作为新的 task-notification 回流。"
    )
    is_system_tool = True
    sandbox_path_param = None
    params_model = _SendParams

    def __init__(self, manager: BackgroundManager) -> None:
        self._mgr = manager

    async def run(
        self, ctx: ToolContext, name: str, message: str
    ) -> ToolResult:
        ok, msg = await self._mgr.send_message(name, message, turn=ctx.turn)
        return ToolResult(msg, is_error=not ok)
