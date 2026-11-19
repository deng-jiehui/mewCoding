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
from mewcode.subagent.archive import (
    directory, read_records, restore_handle, save_handle, valid_record,
)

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
    evidence_ids: list[str] = field(default_factory=list)
    compression: dict = field(default_factory=dict)
    archived: dict | None = None

    @property
    def tool_count(self) -> int:
        return (self.handle.tool_count if self.handle
                else (self.archived or {}).get("tool_count", 0))


def _notification(info: TaskInfo) -> str:
    body = (info.error or info.result or "")[:_MAX_NOTICE_RESULT]
    return (
        "<task-notification>\n"
        f"task_id: {info.id}\n"
        f"name: {info.name}\n"
        f"status: {info.status}\n"
        f"result: {body}\n"
        f"evidence_ids: {', '.join(info.evidence_ids)}\n"
        "</task-notification>"
    )


class BackgroundManager:
    """后台子 Agent 任务表；索引恢复后按需重建句柄。"""

    def __init__(self) -> None:
        self._seq = 0
        self._tasks: "dict[str, TaskInfo]" = {}
        self.notices: "deque[str]" = deque()
        self._parent_store = None
        self._deps = None

    async def bind_session(self, store, deps=None) -> None:
        """切换会话并恢复任务索引，不自动重启任务或消费模型预算。"""
        await self.cancel_all()
        self._tasks.clear()
        self.notices.clear()
        self._seq = 0
        deps = deps or self._deps
        self._parent_store, self._deps = store, deps
        if deps is None:
            return
        deps.parent_ctx.evidence_sources = {}
        if store is None or store.path is None:
            return
        try:
            records = read_records(directory(store), store.session_id)
        except (OSError, ValueError) as exc:
            deps.emit(f"[subagent] 子任务索引恢复失败：{exc}")
            return
        for agent_id, record in records.items():
            try:
                valid_record(agent_id, record)
                self._export_archived(record.get("evidence_ids", []), agent_id)
                ref = record.get("task_ref")
                if ref is None:
                    # 前台及 Skill 记录留档，不额外制造后台任务。
                    continue
                if (not isinstance(ref, str) or not ref.startswith("t")
                        or not ref[1:].isdigit() or ref in self._tasks):
                    raise ValueError("子任务编号无效或重复")
                self._seq = max(self._seq, int(ref[1:]))
                status = record["status"]
                error = record.get("error")
                if status == "running":
                    status = "failed"
                    error = "上次执行已中断；检查实际结果后可发送新指令继续"
                info = TaskInfo(
                    id=ref, name=record["name"], kind=record["task_kind"],
                    title=record["title"], status=status,
                    result=record.get("result"), error=error,
                    usage=dict(record["usage"]),
                    evidence_ids=list(record.get("evidence_ids", [])),
                    compression=dict(record.get("compression", {})),
                    archived=record,
                )
                self._tasks[ref] = info
            except (OSError, ValueError, KeyError, TypeError) as exc:
                deps.emit(f"[subagent] 跳过损坏的子任务记录：{exc}")

    def _export_archived(self, evidence_ids: list[str], agent_id: str) -> None:
        from mewcode.context.evidence import EvidenceStore

        parent = self._deps.parent_ctx
        if parent.evidence_sources is None:
            parent.evidence_sources = {}
        root = self._parent_store.path.parent.parent.parent
        source = EvidenceStore(root, self._parent_store.session_id, agent_id)
        for evidence_id in evidence_ids:
            try:
                source.read_evidence(evidence_id)
                parent.evidence_sources[evidence_id] = source
            except (OSError, ValueError) as exc:
                self._deps.emit(f"[subagent] 证据暂不可读取：{exc}")

    @staticmethod
    def _attach(info: TaskInfo) -> None:
        handle = info.handle
        handle.task_ref, handle.task_kind = info.id, info.kind
        handle.title = info.title
        save_handle(handle)

    @staticmethod
    def _mark_cancelled(handle: SubAgentHandle) -> None:
        from mewcode.context.state import evolve_state

        handle.status = "cancelled"
        tracker = handle.state_tracker
        if tracker is not None and tracker.state.lifecycle != "cancelled":
            tracker.state = evolve_state(
                tracker.state, lifecycle="cancelled", stop_reason="cancelled",
                active_calls=(), recovery_hint="检查中断前的实际结果后继续",
            )
            try:
                tracker.store.save_state(tracker.state)
            except OSError as exc:
                handle.deps.emit(f"[subagent] 取消状态保存失败：{exc}")

    @staticmethod
    def _collect(info: TaskInfo) -> None:
        """归集真实终态与累计用量，只授权回传的必要证据。"""
        handle = info.handle
        info.status, info.error = handle.status, handle.error
        info.result = handle.result
        info.usage = dict(handle.usage)
        info.compression = dict(handle.compression)
        tracker = handle.state_tracker
        info.evidence_ids = (
            [ref.id for ref in tracker.state.evidence[-8:]] if tracker else []
        )
        ctx = handle.deps.parent_ctx
        if (ctx.evidence_store is not None
                and ctx.evidence_store.task_id != handle.task_id):
            # 会话切换时，旧任务的迟到结束不得授权给新会话。
            save_handle(handle)
            return
        if ctx.evidence_sources is None:
            ctx.evidence_sources = {}
        for evidence_id in info.evidence_ids:
            ctx.evidence_sources[evidence_id] = tracker.evidence_store
        save_handle(handle)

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
        self._attach(info)
        info.task = asyncio.create_task(self._drive(info))
        info.task.add_done_callback(
            lambda task: self._finish(info)
            if task.cancelled() and info.finished is None else None
        )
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
        self._attach(info)
        info.task = task
        task.add_done_callback(lambda _t, i=info: self._finish(i))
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
            info.handle.result = text
            self._collect(info)
        except asyncio.CancelledError:
            self._mark_cancelled(info.handle)
            self._collect(info)
        except Exception as e:
            info.handle.status = "failed"
            info.handle.error = str(e)
            self._collect(info)
        finally:
            info.finished = time.monotonic()
            save_handle(info.handle)
            self._publish(info)

    def _finish(self, info: TaskInfo) -> None:
        """adopt 路径的完成回调：task 已结束，结果已在 task.result()。"""
        info.finished = time.monotonic()
        try:
            text, usage = info.task.result()
            self._collect(info)
        except asyncio.CancelledError:
            self._mark_cancelled(info.handle)
            self._collect(info)
        except Exception as e:
            info.handle.status = "failed"
            info.handle.error = str(e)
            self._collect(info)
        save_handle(info.handle)
        self._publish(info)

    def _publish(self, info: TaskInfo) -> None:
        if (self._parent_store is not None
                and info.handle.task_id != self._parent_store.session_id):
            return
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

    async def send_message(self, ref: str, message: str) -> tuple[bool, str]:
        """给存活任务追加新任务并重跑（AC15）。返回 (ok, 说明)。"""
        info = self.find(ref)
        if info is None:
            return False, f"未找到任务 {ref}"
        if info.status == "running":
            return False, f"任务 {ref} 仍在运行，不能追加消息"
        if info.status == "cancelled":
            return False, f"任务 {ref} 已终止"
        if info.handle is None:
            if info.archived is None or self._deps is None:
                return False, f"任务 {ref} 无可复活句柄"
            try:
                info.handle = await restore_handle(
                    info.archived, self._deps, self._parent_store,
                )
            except (OSError, ValueError, KeyError, TypeError) as exc:
                return False, f"任务 {ref} 恢复失败：{exc}"
        if not info.handle.ctx.cwd.is_dir():
            return False, f"子任务执行目录已不存在：{info.handle.ctx.cwd}"
        # done/failed → 复活重跑
        info.handle.conv.add("user", message)
        info.status = "running"
        info.error = None
        info.result = None
        info.handle.status = "running"
        save_handle(info.handle)
        info.finished = None
        info.task = asyncio.create_task(self._drive(info))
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
