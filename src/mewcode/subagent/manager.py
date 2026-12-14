"""后台任务管理器：任务表、状态/结果/用量追踪、notices 队列、复活。

完成（done/failed/cancelled）统一落表 + `<task-notification>` 入队，
由 NoticeReminder 下轮请求注入主对话——不插消息，不破坏角色交替。
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from dataclasses import dataclass, field

from mewcode.subagent.runner import SubAgentHandle, run_once
from mewcode.turn import TurnState

_MAX_NOTICE_RESULT = 2000  # notification 里回流的 result 截断长度


@dataclass
class TaskInfo:
    """一条后台任务记录。"""

    id: str                      # "t1","t2"…
    name: str                    # 角色名或 "fork"
    kind: str                    # role|fork|hook|skill
    title: str                   # 首行摘要
    status: str = "running"      # running|done|failed|cancelled
    handle: "SubAgentHandle | None" = None   # 复活载体（send_message）
    result: "str | None" = None
    usage: dict = field(default_factory=dict)
    task: "asyncio.Task | None" = None
    started: float = field(default_factory=time.monotonic)
    finished: "float | None" = None
    error: "str | None" = None

    @property
    def tool_count(self) -> int:
        return self.handle.tool_count if self.handle else 0


def _notification(info: TaskInfo) -> str:
    body = (info.result or info.error or "")[:_MAX_NOTICE_RESULT]
    return (
        "<task-notification>\n"
        f"task_id: {info.id}\n"
        f"name: {info.name}\n"
        f"status: {info.status}\n"
        f"result: {body}\n"
        "</task-notification>"
    )


class BackgroundManager:
    """后台子 Agent 任务表。只活在会话内存，不做持久化。"""

    def __init__(self) -> None:
        self._seq = 0
        self._tasks: "dict[str, TaskInfo]" = {}
        self.notices: "deque[str]" = deque()

    # ---- 生命周期 ----

    def spawn(
        self, handle: SubAgentHandle, kind: str, title: str
    ) -> TaskInfo:
        """注册一条后台任务并开跑。返回立即，结果经 notices 回流。"""
        self._seq += 1
        info = TaskInfo(
            id=f"t{self._seq}", name=handle.name, kind=kind,
            title=title.splitlines()[0][:60] if title else "",
            handle=handle,
        )
        self._tasks[info.id] = info
        info.task = asyncio.create_task(self._drive(info))
        if handle.ctx.turn is not None:
            handle.ctx.turn.track(info.task)
        return info

    def adopt(
        self, task: "asyncio.Task", handle: SubAgentHandle,
        kind: str, title: str,
    ) -> TaskInfo:
        """接管一个已在跑的任务（前台超时/ESC 转后台路径）。"""
        self._seq += 1
        info = TaskInfo(
            id=f"t{self._seq}", name=handle.name, kind=kind,
            title=title.splitlines()[0][:60] if title else "",
            handle=handle,
        )
        self._tasks[info.id] = info
        info.task = task
        task.add_done_callback(lambda _t, i=info: self._finish(i))
        if handle.ctx.turn is not None:
            handle.ctx.turn.track(task)
        return info

    async def _drive(self, info: TaskInfo) -> None:
        """spawn 路径的执行体：run_once → finalize → 落表 → notification。"""
        try:
            text, usage = await run_once(info.handle)
            # isolation: worktree 按需清理（clean 自动删、dirty 保留+路径）
            if info.handle and info.handle.worktree is not None:
                mgr = info.handle.deps.worktree_mgr
                if mgr is not None:
                    note = await mgr.finalize(info.handle.worktree)
                    text = f"{text}\n\n---\n{note}"
            info.result = text
            info.usage = usage
            info.status = "done"
        except asyncio.CancelledError:
            info.status = "cancelled"
            raise
        except Exception as e:
            info.status = "failed"
            info.error = str(e)
        finally:
            info.finished = time.monotonic()
        self.notices.append(_notification(info))

    def _finish(self, info: TaskInfo) -> None:
        """adopt 路径的完成回调：task 已结束，结果已在 task.result()。"""
        info.finished = time.monotonic()
        try:
            text, usage = info.task.result()
            info.result, info.usage, info.status = text, usage, "done"
        except asyncio.CancelledError:
            info.status = "cancelled"
        except Exception as e:
            info.status = "failed"
            info.error = str(e)
        self.notices.append(_notification(info))

    # ---- 查询 ----

    def list(self) -> list[TaskInfo]:
        return list(self._tasks.values())

    def get(self, task_id: str) -> "TaskInfo | None":
        return self._tasks.get(task_id)

    def find(self, ref: str) -> "TaskInfo | None":
        """按 id 或 name 找（send_message 寻址）。"""
        if ref in self._tasks:
            return self._tasks[ref]
        for t in self._tasks.values():
            if t.name == ref:
                return t
        return None

    # ---- 控制 ----

    def stop(self, task_id: str) -> str:
        info = self._tasks.get(task_id)
        if info is None:
            return f"未知任务 {task_id}"
        if info.status != "running":
            return f"任务 {task_id} 已结束（{info.status}）"
        if info.task:
            info.task.cancel()
        info.status = "cancelled"
        return f"任务 {task_id} 已取消"

    async def send_message(self, ref: str, message: str, *, turn: TurnState | None = None) -> tuple[bool, str]:
        """给存活任务追加新任务并重跑（AC15）。返回 (ok, 说明)。"""
        info = self.find(ref)
        if info is None:
            return False, f"未找到任务 {ref}"
        if info.handle is None:
            return False, f"任务 {ref} 无可复活句柄"
        if info.status == "running":
            return False, f"任务 {ref} 仍在运行，不能追加消息"
        if info.status == "cancelled":
            return False, f"任务 {ref} 已终止"
        # done/failed → 复活重跑
        info.handle.conv.add("user", message)
        info.handle.ctx.turn = turn
        info.status = "running"
        info.finished = None
        info.task = asyncio.create_task(self._drive(info))
        if turn is not None:
            turn.track(info.task)
        return True, f"任务 {ref} 已接管新任务，重新运行中"

    async def cancel_all(self, timeout: float = 2.0) -> None:
        """session 收尾：取消全部 running 任务并短暂等待。"""
        running = [
            t.task for t in self._tasks.values()
            if t.status == "running" and t.task
        ]
        for t in running:
            t.cancel()
        if running:
            await asyncio.wait(running, timeout=timeout)
