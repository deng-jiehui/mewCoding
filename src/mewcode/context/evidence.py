"""证据快照、受控存储和仓库版本核验；不解析模型声称的执行结果。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import AwareDatetime, Field, StrictInt, model_validator

from mewcode.context.model import NonBlank, _FrozenModel, utc_now
from mewcode.providers.base import ToolCallDone
from mewcode.tools.base import ToolResult

Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
EvidenceId = Annotated[str, Field(pattern=r"^ev-[0-9a-f]{32}$")]
_RUNTIME_DIRS = {"context", "tool-results", "sessions", "memory"}


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json(data: object) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True)


def atomic_write(path: Path, text: str) -> None:
    """先完整写入同目录临时文件，再原子替换；失败保留旧快照。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent,
            prefix=".pending-", suffix=".tmp", delete=False,
        ) as stream:
            temp = Path(stream.name)
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def storage_directory(cwd: Path, task_id: str, agent_id: str) -> Path:
    """身份组合散列为目录名，任务及 Agent ID 不参与路径拼接。"""
    key = _digest(_json([task_id, agent_id]).encode("utf-8"))
    return Path(cwd).resolve() / ".mewcode" / "context" / key


class FileVersion(_FrozenModel):
    path: NonBlank
    sha256: Digest | None


class RepoSnapshot(_FrozenModel):
    root: NonBlank
    branch: str | None = None
    head: str | None = None
    worktree_hash: Digest | None = None
    files: tuple[FileVersion, ...] = ()
    captured_at: AwareDatetime = Field(default_factory=utc_now)

    def version(self) -> dict:
        """采集时间不参与版本相等判断。"""
        return self.model_dump(exclude={"captured_at"})


def _file_version(path: Path) -> FileVersion:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(65536), b""):
                digest.update(chunk)
    except FileNotFoundError:
        return FileVersion(path=str(path), sha256=None)
    return FileVersion(path=str(path), sha256=digest.hexdigest())


def _git(cwd: Path, *args: str) -> bytes | None:
    result = subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True,
        timeout=5, check=False,
    )
    return result.stdout if result.returncode == 0 else None


def _is_runtime_file(name: str) -> bool:
    parts = Path(name).parts
    return (
        len(parts) >= 2 and parts[0] == ".mewcode"
        and parts[1] in _RUNTIME_DIRS
    )


def capture_repository(cwd: Path, *, paths=()) -> RepoSnapshot:
    """记录分支、HEAD、暂存区及工作树内容；非 Git 仅跟踪明确文件。"""
    cwd = Path(cwd).resolve()
    # 搜索工具的 path 可以是目录，不将其当文件打开或声明目录内容哈希。
    files = tuple(
        _file_version(p) for p in sorted({
            (cwd / Path(p)).resolve() for p in paths
        })
        if not p.is_dir()
    )
    try:
        root_data = _git(cwd, "rev-parse", "--show-toplevel")
    except FileNotFoundError:
        root_data = None
    if root_data is None:
        return RepoSnapshot(root=str(cwd), files=files)
    root = Path(os.fsdecode(root_data).strip()).resolve()
    head = _git(root, "rev-parse", "--verify", "HEAD")
    branch = _git(root, "symbolic-ref", "--quiet", "--short", "HEAD")
    names = _git(root, "ls-files", "-z", "--cached", "--others",
                 "--exclude-standard")
    index = _git(root, "ls-files", "--stage", "-z")
    if names is None or index is None:
        raise OSError("无法采集仓库文件版本")
    digest = hashlib.sha256(index)
    for name in sorted(set(names.split(b"\0")) - {b""}):
        filename = os.fsdecode(name)
        if _is_runtime_file(filename):
            continue
        path = root / filename
        if path.is_dir():
            # 子模块内部版本无法由当前仓库完整证明，保守拒绝核验。
            raise OSError("仓库含子模块目录，无法完整核验证据版本")
        version = _file_version(path)
        digest.update(_json([filename, version.sha256]).encode("utf-8"))
    return RepoSnapshot(
        root=str(root), head=os.fsdecode(head).strip() if head else None,
        branch=os.fsdecode(branch).strip() if branch else None,
        worktree_hash=digest.hexdigest(), files=files,
    )


class EvidenceRef(_FrozenModel):
    id: EvidenceId
    task_id: NonBlank
    agent_id: NonBlank
    call_id: NonBlank
    tool_name: NonBlank
    kind: Literal["command", "file", "tool"]
    outcome: Literal["succeeded", "failed", "cancelled", "unknown"]
    content_hash: Digest
    exit_code: StrictInt | None = None
    before: RepoSnapshot
    after: RepoSnapshot
    created_at: AwareDatetime = Field(default_factory=utc_now)


def _outcome(name: str, is_error: bool, exit_code: int | None) -> str:
    if is_error or exit_code not in (None, 0):
        return "failed"
    if name == "run_command" and exit_code is None:
        return "unknown"
    return "succeeded"


def _kind(name: str) -> str:
    if name == "run_command":
        return "command"
    if name in {"read_file", "write_file", "edit_file"}:
        return "file"
    return "tool"


class EvidenceRecord(_FrozenModel):
    ref: EvidenceRef
    arguments_json: NonBlank
    content: str
    is_error: bool

    @model_validator(mode="after")
    def check_content(self) -> EvidenceRecord:
        payload = _json([
            self.arguments_json, self.content, self.is_error,
            self.ref.exit_code,
        ])
        if _digest(payload.encode("utf-8")) != self.ref.content_hash:
            raise ValueError("证据内容哈希不一致")
        if not isinstance(json.loads(self.arguments_json), dict):
            raise ValueError("工具参数必须是 JSON 对象")
        if self.ref.kind != _kind(self.ref.tool_name):
            raise ValueError("证据类型与工具名称不一致")
        if self.ref.outcome != "cancelled" and self.ref.outcome != _outcome(
            self.ref.tool_name, self.is_error, self.ref.exit_code,
        ):
            raise ValueError("证据结论与真实退出码或错误标志不一致")
        return self


class EvidenceSlice(_FrozenModel):
    """受控证据正文的一段视图，不复制或持久化正文。"""

    evidence_id: EvidenceId
    content: str
    offset: int = Field(ge=0)
    next_offset: int | None = Field(default=None, ge=0)
    total_chars: StrictInt = Field(ge=0)
    validity: Literal["valid", "stale", "unknown", "unavailable"]


class EvidenceStore:
    """按任务和 Agent 隔离；证据 ID 只索引当前受控目录。"""

    def __init__(self, cwd: Path, task_id: str, agent_id: str) -> None:
        self.task_id = _identity(task_id)
        self.agent_id = _identity(agent_id)
        self.directory = storage_directory(cwd, task_id, agent_id) / "evidence"

    def record_tool_result(
        self, call: ToolCallDone, result: ToolResult, *,
        before: RepoSnapshot, after: RepoSnapshot, cancelled: bool = False,
    ) -> EvidenceRef:
        """仅由运行时调用；命令退出码未知时不能推断为通过。"""
        outcome = "cancelled" if cancelled else _outcome(
            call.name, result.is_error, result.exit_code,
        )
        arguments = _json(call.input)
        content = (
            result.raw_content if result.raw_content is not None
            else result.content
        )
        payload = _json([
            arguments, content, result.is_error, result.exit_code,
        ])
        ref = EvidenceRef(
            id="ev-" + uuid4().hex, task_id=self.task_id,
            agent_id=self.agent_id, call_id=call.id, tool_name=call.name,
            kind=_kind(call.name),
            outcome=outcome, exit_code=result.exit_code,
            content_hash=_digest(payload.encode("utf-8")),
            before=before, after=after,
        )
        record = EvidenceRecord(
            ref=ref, arguments_json=arguments, content=content,
            is_error=result.is_error,
        )
        atomic_write(
            self.directory / f"{ref.id}.json", record.model_dump_json(),
        )
        return ref

    def read_evidence(self, evidence_id: str) -> EvidenceRecord:
        if not re.fullmatch(r"ev-[0-9a-f]{32}", evidence_id):
            raise ValueError("无效证据 ID")
        path = self.directory / f"{evidence_id}.json"
        if not path.resolve().is_relative_to(self.directory.resolve()):
            raise ValueError("证据路径越界")
        record = EvidenceRecord.model_validate_json(
            path.read_text(encoding="utf-8"),
        )
        if (
            record.ref.id != evidence_id
            or record.ref.task_id != self.task_id
            or record.ref.agent_id != self.agent_id
        ):
            raise ValueError("证据不属于当前任务或 Agent")
        return record

    def read_slice(
        self, evidence_id: str, *, offset: int = 0, limit: int = 4000,
        cwd: Path | None = None,
    ) -> EvidenceSlice:
        """按字符分页读取正文；单次读取有固定上限，不写入新证据。"""
        if type(offset) is not int or offset < 0:
            raise ValueError("offset 必须是非负整数")
        if type(limit) is not int or limit <= 0 or limit > 12000:
            raise ValueError("limit 必须在 1 到 12000 之间")
        try:
            record = self.read_evidence(evidence_id)
        except FileNotFoundError as exc:
            raise ValueError("证据不存在") from exc
        if offset > len(record.content):
            raise ValueError("offset 超出证据正文范围")
        end = min(offset + limit, len(record.content))
        validity = (
            self.check_evidence(record.ref, Path(cwd).resolve())
            if cwd is not None else "unknown"
        )
        return EvidenceSlice(
            evidence_id=record.ref.id,
            content=record.content[offset:end],
            offset=offset,
            next_offset=end if end < len(record.content) else None,
            total_chars=len(record.content),
            validity=validity,
        )

    def check_evidence(
        self, ref: EvidenceRef, cwd: Path, *,
        current: RepoSnapshot | None = None,
    ) -> str:
        """有效仅指记录完整且版本适用，不证明其支持任意语义结论。"""
        try:
            if self.read_evidence(ref.id).ref != ref:
                return "unavailable"
            if ref.tool_name not in {"write_file", "edit_file"} and (
                ref.before.version() != ref.after.version()
            ):
                return "stale"
            if current is None:
                current = capture_repository(
                    cwd, paths=[f.path for f in ref.after.files],
                )
            else:
                # 共用一次采集的版本，但每条证据只比较自己的文件集合。
                files = {file.path: file for file in current.files}
                if any(file.path not in files for file in ref.after.files):
                    return "unknown"
                current = current.model_copy(update={
                    "files": tuple(files[file.path] for file in ref.after.files),
                })
            if current.version() != ref.after.version():
                return "stale"
            if current.worktree_hash is None and not current.files:
                return "unknown"
            return "valid"
        except (OSError, ValueError, subprocess.SubprocessError):
            return "unavailable"


def _identity(value: str) -> str:
    """存储器身份也须遵守模型的非空字符串约束。"""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("任务和 Agent ID 不能为空")
    return value
