"""可持久化的任务进度和文件工具检查点。"""

from __future__ import annotations

import asyncio
import base64
import difflib
import os
import secrets
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal

from pydantic import BaseModel, Field, PrivateAttr

MAX_SNAPSHOT_BYTES = 512 * 1024


@dataclass(frozen=True)
class VerificationOut:
    command: str
    status: Literal["passed", "failed", "skipped", "cancelled"]
    exit_code: int | None
    output: str = ""
    workspace: str | None = None


def _decode(value: str | None) -> bytes | None:
    return base64.b64decode(value, validate=True) if value is not None else None


def _encode(value: bytes | None) -> str | None:
    return base64.b64encode(value).decode("ascii") if value is not None else None


class PlanStep(BaseModel):
    text: str = Field(min_length=1, max_length=200)
    status: Literal["pending", "in_progress", "completed"]


class WorkspacePath(BaseModel):
    workspace: str
    path: str


class FileChange(WorkspacePath):
    before: str | None
    after: str

    def contains_line(self, number: int) -> bool:
        """复核定位不能超过本轮已跟踪的变更后范围。"""
        return 1 <= number <= len((_decode(self.after) or b"").splitlines())

    def review_offsets(self) -> tuple[int, ...]:
        """仅计算变更后的定位行。复核内容仍需通过有权限的工具重新读取。"""
        before = (_decode(self.before) or b"").decode("utf-8", "replace").splitlines()
        after = (_decode(self.after) or b"").decode("utf-8", "replace").splitlines()
        if not before or not after:
            return (1,)
        # 缩小匹配区间，避免在包含大量重复行的大文件上反复比对。
        prefix = 0
        shorter = min(len(before), len(after))
        while prefix < shorter and before[prefix] == after[prefix]:
            prefix += 1
        tail = 0
        while tail < shorter - prefix and before[-1 - tail] == after[-1 - tail]:
            tail += 1
        left = before[prefix : len(before) - tail]
        right = after[prefix : len(after) - tail]
        if len(left) + len(right) > 20_000:
            positions = [prefix, prefix + len(right) - 1]
        else:
            matcher = difflib.SequenceMatcher(None, left, right)
            positions = [
                prefix + start
                for tag, _, _, start, _ in matcher.get_opcodes()
                if tag != "equal"
            ]
        offsets = []
        for position in positions:
            start = max(1, min(position + 1, len(after)) - 3)
            if not offsets or start >= offsets[-1] + 12:
                offsets.append(start)
        if len(offsets) > 3:
            return offsets[0], offsets[len(offsets) // 2], offsets[-1]
        return tuple(offsets) or (1,)


class WorkerReport(BaseModel):
    role: str
    status: str
    evidence: list[str] = Field(default_factory=list)
    tool_count: int = 0
    verified_findings: int = 0
    tokens: int = 0


class CoordinationReport(BaseModel):
    mode: str = "solo"
    reason: str = ""
    workers: list[WorkerReport] = Field(default_factory=list)
    planner_tokens: int = 0
    block_delegation: bool = False


class TurnState(BaseModel):
    coordination: CoordinationReport = Field(default_factory=CoordinationReport)
    id: str = Field(default_factory=lambda: secrets.token_hex(6), pattern=r"^[a-f0-9]{12}$")
    started_at: float = Field(default_factory=time.time)
    changes: list[FileChange] = Field(default_factory=list)
    omitted: list[WorkspacePath | str] = Field(default_factory=list)
    plan: list[PlanStep] = Field(default_factory=list)
    plan_updated: bool = False
    verification: list[VerificationOut] = Field(default_factory=list)
    undone: bool = False
    undone_workspaces: set[str] = Field(default_factory=set)
    _changed_workspaces: set[Path] = PrivateAttr(default_factory=set)
    _tasks: set[asyncio.Task] = PrivateAttr(default_factory=set)

    def mark_changed(self, cwd: Path) -> None:
        self._changed_workspaces.add(cwd.resolve())

    def changed_workspaces(self) -> list[Path]:
        return sorted(self._changed_workspaces)

    def track(self, task: asyncio.Task) -> None:
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def wait_for_delegates(self) -> None:
        while self._tasks:
            # 后台任务归会话管理。正常结束等它们写完再验证，取消等待不取消任务。
            await asyncio.wait(tuple(self._tasks))

    def summary(self) -> str:
        labels = {"passed": "通过", "failed": "未通过", "skipped": "未运行", "cancelled": "已取消"}
        return "\n".join(
            f"{labels[check.status]} · {check.command}"
            + (f" · {check.workspace}" if check.workspace else "")
            + f"\n{check.output}"
            for check in self.verification
        )

    def remember(self, root: Path, path: Path, before: bytes | None, after: bytes) -> None:
        if before != after:
            self.mark_changed(root)
        relative = path.relative_to(root).as_posix()
        encoded_after = _encode(after)
        for change in self.changes:
            if change.workspace == str(root) and change.path == relative:
                if change.after != _encode(before):
                    self.omit(root, path)
                elif change.before == encoded_after:
                    self.changes.remove(change)
                else:
                    change.after = encoded_after
                return
        omitted = WorkspacePath(workspace=str(root), path=relative)
        if before != after and omitted not in self.omitted and relative not in self.omitted:
            self.changes.append(FileChange(
                workspace=str(root), path=relative, before=_encode(before), after=encoded_after,
            ))

    def omit(self, root: Path, path: Path) -> None:
        self.mark_changed(root)
        relative = path.relative_to(root).as_posix()
        self.changes[:] = [
            item for item in self.changes
            if item.workspace != str(root) or item.path != relative
        ]
        omitted = WorkspacePath(workspace=str(root), path=relative)
        if omitted not in self.omitted:
            self.omitted.append(omitted)

    def plan_text(self) -> str:
        labels = {"pending": "待办", "in_progress": "进行中", "completed": "完成"}
        return "\n".join(f"[{labels[step.status]}] {step.text}" for step in self.plan)

    def diff(self) -> str:
        chunks = []
        multiple_workspaces = len({item.workspace for item in self.changes}) > 1
        for change in self.changes:
            before = (_decode(change.before) or b"").decode("utf-8", errors="replace").splitlines(keepends=True)
            after = _decode(change.after).decode("utf-8", errors="replace").splitlines(keepends=True)
            old_name = f"a/{change.path}" if change.before is not None else "/dev/null"
            diff = difflib.unified_diff(before, after, fromfile=old_name, tofile=f"b/{change.path}")
            header = f"工作区 {change.workspace}\n" if multiple_workspaces else ""
            chunks.append(header + "".join(line if line.endswith("\n") else line + "\n" for line in diff))
        if self.omitted:
            names = [
                item if isinstance(item, str) else str(Path(item.workspace) / item.path)
                for item in self.omitted
            ]
            chunks.append("未保存快照：" + "、".join(names))
        return "\n".join(chunks)

    def workspace_change_count(self, cwd: Path) -> int:
        root = str(cwd.resolve())
        return sum(change.workspace == root for change in self.changes)

    def undo(self, cwd: Path) -> int:
        cwd = cwd.resolve()
        if self.undone or str(cwd) in self.undone_workspaces:
            raise ValueError("本轮已经撤销")
        changes = [change for change in self.changes if change.workspace == str(cwd)]
        if not changes:
            raise ValueError("本轮在当前工作目录没有可撤销的快照")
        prepared = []
        for change in changes:
            path = cwd / change.path
            if (
                path != path.resolve()
                or not path.is_relative_to(cwd) or path == cwd
            ):
                raise ValueError(f"快照不属于当前工作目录：{change.path}")
            before, after = _decode(change.before), _decode(change.after)
            current = _file_bytes(path)
            if current == before:
                continue
            if current != after:
                raise ValueError(f"文件在本轮后发生变化：{change.path}")
            prepared.append((path, before, after))
        for path, before, after in prepared:
            if path != path.resolve() or _file_bytes(path) != after:
                raise ValueError(f"文件在还原期间发生变化：{path.name}")
            if before is None:
                path.unlink()
            else:
                _atomic_restore(path, before)
        self.undone_workspaces.add(str(cwd))
        self.undone = all(change.workspace in self.undone_workspaces for change in self.changes)
        return len(prepared)


def _file_bytes(path: Path) -> bytes | None:
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_SNAPSHOT_BYTES:
        raise ValueError(f"无法核对快照对应的文件：{path.name}")
    return path.read_bytes()


def _atomic_restore(path: Path, data: bytes) -> None:
    mode = stat.S_IMODE(path.stat().st_mode)
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            file.write(data)
        temporary.chmod(mode)
        os.replace(temporary, path)
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)
