"""AgentLoop 状态观察器；采集客观事件，不推断任务语义或自动验收。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Callable

from mewcode.context.evidence import (
    EvidenceRef,
    RepoSnapshot,
    capture_repository,
)
from mewcode.context.contract import create_contract, update_contract
from mewcode.context.model import RequirementSource
from mewcode.context.policy import ContextPolicy, SummaryCandidate
from mewcode.context.state import (
    StateChanges, StateStore, WorkingState, apply_state_changes,
    create_state, evolve_state, refresh_evidence,
)
from mewcode.providers.base import ToolCallDone
from mewcode.tools.base import ToolResult

_SEMANTIC_FIELDS = ("phase", "next_action", "blocked_reason", "items")


async def _io(function, *args, **kwargs):
    """取消时先等当前写入结束，避免后台旧快照晚于终态覆盖。"""
    task = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise


class StateTracker:
    """一个任务/Agent 一个实例；所有状态更新共用同一把异步锁。"""

    def __init__(
        self, cwd: Path, task_id: str, agent_id: str, *,
        state: WorkingState | None = None,
    ) -> None:
        self.store = StateStore(cwd, task_id, agent_id)
        self.evidence_store = self.store.evidence_store
        self.state = state if state is not None else create_state(
            task_id, agent_id,
        )
        self.contract = create_contract(task_id)
        self.snapshot_boundary: dict | None = None
        self._snapshot_state: WorkingState | None = None
        self.policy = ContextPolicy()
        if (self.state.task_id, self.state.agent_id) != (task_id, agent_id):
            raise ValueError("初始状态不属于当前任务或 Agent")
        self._lock = asyncio.Lock()
        self._pending: dict[
            str, list[tuple[ToolCallDone, RepoSnapshot, Path]]
        ] = {}
        self._evidence_by_call: dict[str, list[EvidenceRef]] = {}

    def summary_version(self) -> tuple:
        """只固定语义与压缩边界，工具事实追加不构成冲突。"""
        return (
            self.contract,
            tuple(getattr(self.state, name) for name in _SEMANTIC_FIELDS),
            dict(self.snapshot_boundary) if self.snapshot_boundary else None,
        )

    def take_evidence(self, call_id: str) -> EvidenceRef | None:
        """取出一次执行对应的证据，允许模型重复使用同一个调用 ID。"""
        refs = self._evidence_by_call.get(call_id)
        if not refs:
            return None
        ref = refs.pop(0)
        if not refs:
            self._evidence_by_call.pop(call_id, None)
        return ref

    async def apply_summary_candidate(
        self,
        candidate: SummaryCandidate,
        *,
        sources: dict[str, tuple[str, str]],
        boundary: dict, cwd: Path,
        evidence_ids: set[str] | None = None,
        expected_version: tuple | None = None,
        is_current: Callable[[], bool] | None = None,
        publish: Callable[[str], None] | None = None,
    ) -> str | None:
        """校验范围后同步发布内存结果；磁盘失败单独返回告警。"""
        async with self._lock:
            if (expected_version is not None
                    and self.summary_version() != expected_version):
                raise ValueError("摘要期间任务语义或压缩边界已变化")
            if is_current is not None and not is_current():
                raise ValueError("摘要期间原始消息已变化")
            contract = self.contract
            for source_id, changes in candidate.contract_changes.items():
                source_data = sources.get(source_id)
                if source_data is None:
                    raise ValueError(f"摘要引用未知来源: {source_id}")
                kind, text = source_data
                source = RequirementSource(
                    source_id=source_id, kind=kind, text=text,
                )
                result = update_contract(
                    contract, task_id=self.state.task_id, source=source,
                    changes=changes, expected_revision=contract.revision,
                )
                contract = result.contract
            allowed = (
                {ref.id for ref in self.state.evidence}
                if evidence_ids is None else set(evidence_ids)
            )
            if self._snapshot_state is not None:
                allowed.update(ref.id for ref in self._snapshot_state.evidence)
            # 边界投影仅包含已压缩证据；尾部事实仍保存在 live state。
            state = WorkingState.model_validate({
                **self.state.model_dump(),
                "evidence": tuple(
                    ref for ref in self.state.evidence if ref.id in allowed
                ),
                "items": tuple(
                    item for item in self.state.items
                    if set(item.evidence_ids) <= allowed
                ),
                "active_calls": (),
                "modified_files": tuple(dict.fromkeys(
                    file.path for ref in self.state.evidence
                    if ref.id in allowed and ref.tool_name in {
                        "write_file", "edit_file",
                    }
                    for file in ref.after.files
                )),
            })
            if candidate.state_changes is not None:
                state = apply_state_changes(
                    state, candidate.state_changes,
                    expected_revision=state.revision,
                    evidence_store=self.evidence_store, cwd=cwd,
                )
            self.contract = contract
            items = {item.id: item for item in self.state.items}
            items.update({item.id: item for item in state.items})
            self.state = evolve_state(
                self.state, phase=state.phase, next_action=state.next_action,
                blocked_reason=state.blocked_reason,
                items=tuple(items.values()),
            )
            self._snapshot_state = state
            self.snapshot_boundary = dict(boundary)
            # 内存状态与历史发布之间不 await，避免旧候选覆盖异步新消息。
            if publish is not None:
                publish(self.render_snapshot())
            try:
                await _io(
                    self.store.save_context, contract, state,
                    self.snapshot_boundary,
                )
                await _io(self.store.save_state, self.state)
            except OSError as exc:
                return f"压缩状态未保存，当前内存仍有效，重启后可能无法恢复：{exc}"
            return None

    def render_snapshot(self) -> str:
        """渲染当前已压缩范围的 XML；未生成边界时使用 unknown。"""
        return self.policy.render_snapshot(
            self.contract, self._snapshot_state or self.state,
            boundary=self.snapshot_boundary or {
                "through_message": "unknown", "coverage": "unknown",
            },
        )

    async def restore_context(self, *, cwd: Path | None = None) -> bool:
        """恢复关联快照；旧状态格式仍可单独读取。"""
        loaded = await _io(self.store.load_context, cwd=cwd)
        if loaded is None:
            state = await _io(self.store.load_state, cwd=cwd)
            if state is None:
                return False
            self.state = state
            return True
        self.contract, self.state, self.snapshot_boundary = loaded
        self._snapshot_state = self.state
        latest = await _io(self.store.load_state, cwd=cwd)
        if latest is not None and latest.revision >= self.state.revision:
            self.state = latest
        return True

    async def update_state(
        self, changes: StateChanges, *, expected_revision: int, cwd: Path,
    ) -> WorkingState:
        """供 T3 工具包装层调用；任务身份由实例绑定，候选不能覆盖。"""
        async with self._lock:
            updated = await _io(
                apply_state_changes, self.state, changes,
                expected_revision=expected_revision,
                evidence_store=self.evidence_store, cwd=cwd,
            )
            self.state = updated
            await _io(self.store.save_state, updated)
            return updated

    async def _finish_call(
        self, call_id: str, result: ToolResult, *, cancelled: bool = False,
    ) -> None:
        pending = self._pending.get(call_id)
        if not pending:
            return
        call, before, cwd = pending.pop(0)
        if not pending:
            self._pending.pop(call_id, None)
        if call.name == "read_evidence":
            # 读取行为留在对话中，不把返回的片段再次复制为新证据。
            self.state = evolve_state(
                self.state,
                active_calls=tuple(
                    cid for cid in self.state.active_calls if cid != call_id
                ),
            )
            return
        paths = [f.path for f in before.files]
        after = await _io(capture_repository, cwd, paths=paths)
        ref = await _io(
            self.evidence_store.record_tool_result, call, result,
            before=before, after=after, cancelled=cancelled,
        )
        self._evidence_by_call.setdefault(call_id, []).append(ref)
        files = self.state.modified_files
        if (
            ref.outcome == "succeeded"
            and call.name in {"write_file", "edit_file"}
            and isinstance(call.input.get("path"), str)
        ):
            files = tuple(dict.fromkeys([
                *files, str((cwd / call.input["path"]).resolve()),
            ]))
        self.state = evolve_state(
            self.state, evidence=(*self.state.evidence, ref),
            modified_files=files,
            active_calls=tuple(
                cid for cid in self.state.active_calls if cid != call_id
            ),
            last_error=(result.content[:1000] if ref.outcome == "failed"
                        else self.state.last_error),
        )
        self.state = await _io(
            refresh_evidence, self.state, self.evidence_store, cwd,
        )

    async def observe(self, event, cwd: Path) -> None:
        # 延迟导入，避免 context 与 agent 包的初始化循环。
        from mewcode.agent.events import (
            AgentDone, AgentError, RoundStart, ToolCallEnd, ToolCallStart,
        )

        async with self._lock:
            if isinstance(event, RoundStart) and event.n == 1:
                self.state = evolve_state(
                    self.state, lifecycle="running", stop_reason=None,
                    last_error=None, recovery_hint=None,
                )
            elif isinstance(event, ToolCallStart):
                call = ToolCallDone(event.id, event.name, event.input)
                path = event.input.get("path")
                paths = [path] if isinstance(path, str) else []
                # 即使采集失败也保留调用身份，结束时仍可报告未知版本。
                cwd = Path(cwd).resolve()
                self._pending.setdefault(event.id, []).append(
                    (call, RepoSnapshot(root=str(cwd)), cwd),
                )
                before = await _io(capture_repository, cwd, paths=paths)
                self._pending[event.id][-1] = (call, before, cwd)
                self.state = evolve_state(
                    self.state,
                    active_calls=(*self.state.active_calls, event.id),
                )
            elif isinstance(event, ToolCallEnd):
                await self._finish_call(event.id, event.result)
            elif isinstance(event, AgentError):
                self.state = evolve_state(self.state, last_error=event.message)
            elif isinstance(event, AgentDone):
                lifecycle = {
                    "completed": "waiting", "cancelled": "cancelled",
                    "max_iterations": "budget_exhausted",
                    "unknown_tool": "failed", "error": "failed",
                }[event.reason]
                self.state = evolve_state(
                    self.state, lifecycle=lifecycle, stop_reason=event.reason,
                    active_calls=(),
                    recovery_hint={
                        "completed": "等待用户后续输入或任务验收",
                        "cancelled": "检查中断前的实际结果后继续",
                        "max_iterations": "检查未完成事项并决定是否继续",
                        "unknown_tool": "检查可用工具和调用参数后重试",
                        "error": "排查执行错误后重试",
                    }[event.reason],
                )
                try:
                    for call_id in tuple(self._pending):
                        while self._pending.get(call_id):
                            await self._finish_call(
                                call_id,
                                ToolResult("调用未观察到完成，结果未知", True),
                                cancelled=True,
                            )
                finally:
                    await _io(self.store.save_state, self.state)
                return
            else:
                return
            await _io(self.store.save_state, self.state)
