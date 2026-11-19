"""会话存档：JSONL 追加写 + compact 标记 + 恢复修复 + 过期清理。

行协议：{"t":"m",...} 消息行 | {"t":"compact"} 历史重建标记。
标记后逐条重发全量历史 m 行；加载从最后标记之后读。
元信息全靠扫描，无 meta 文件；environment 行保存不进入模型历史的环境基准。
"""

from __future__ import annotations

import json
import hashlib
import os
import secrets
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from mewcode.errors import MewCodeError
from mewcode.providers.base import (
    Message,
    ReminderBlock,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
)

if TYPE_CHECKING:
    from mewcode.context.evidence import RepoSnapshot

DIR_NAME = ".mewcode/sessions"
MAX_LIST = 20
GC_DAYS = 30
TITLE_MAX = 60


def _gen_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)


def _block_to_json(b) -> dict | None:
    if isinstance(b, TextBlock):
        return {"type": "text", "text": b.text}
    if isinstance(b, ToolUseBlock):
        return {"type": "tool_use", "id": b.id, "name": b.name, "input": b.input}
    if isinstance(b, ToolResultBlock):
        result = {
            "type": "tool_result",
            "tool_use_id": b.tool_use_id,
            "content": b.content,
            "is_error": b.is_error,
        }
        if b.evidence_id is not None:
            result["evidence_id"] = b.evidence_id
        return result
    if isinstance(b, ReminderBlock):
        return {"type": "reminder", "text": b.text}
    return None


def _block_from_json(d: dict):
    t = d.get("type")
    if t == "text":
        return TextBlock(d.get("text", ""))
    if t == "tool_use":
        return ToolUseBlock(d.get("id", ""), d.get("name", ""), d.get("input") or {})
    if t == "tool_result":
        return ToolResultBlock(
            d.get("tool_use_id", ""), d.get("content", ""),
            bool(d.get("is_error")), d.get("evidence_id"),
        )
    if t == "reminder":
        return ReminderBlock(d.get("text", ""))
    return None


def _msg_to_line(m: Message) -> dict:
    if isinstance(m.content, str):
        content = [{"type": "text", "text": m.content}]
    else:
        content = [j for b in m.content if (j := _block_to_json(b))]
    row = {"t": "m", "role": m.role, "content": content}
    if m.message_id is not None:
        row["message_id"] = m.message_id
    return row


def history_digest(messages: list[Message]) -> str:
    """规范化消息表示，供压缩批次及关联快照检查一致性。"""
    # 环境基准只绑定消息内容，补齐内部 ID 不使旧档基准失效。
    rows = [_msg_to_line(message) for message in messages]
    for row in rows:
        row.pop("message_id", None)
    return _lines_digest(rows)


def _lines_digest(lines: list[dict]) -> str:
    raw = json.dumps(lines, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _line_to_msg(d: dict) -> Message | None:
    role = d.get("role")
    if role not in ("user", "assistant"):
        return None
    blocks = [b for j in d.get("content", []) if (b := _block_from_json(j))]
    return Message(role, blocks, message_id=d.get("message_id"))


def truncate_dangling(msgs: list[Message]) -> tuple[list[Message], bool]:
    """末尾 assistant 的 tool_use 若无紧邻 tool_result 配对 → 从该处截断。"""
    for i, m in enumerate(msgs):
        if m.role != "assistant" or not isinstance(m.content, list):
            continue
        use_ids = {b.id for b in m.content if isinstance(b, ToolUseBlock)}
        if not use_ids:
            continue
        nxt = msgs[i + 1] if i + 1 < len(msgs) else None
        got = (
            {b.tool_use_id for b in nxt.content if isinstance(b, ToolResultBlock)}
            if nxt and isinstance(nxt.content, list)
            else set()
        )
        if not use_ids <= got:
            return msgs[:i], True
    return msgs, False


@dataclass
class SessionMeta:
    id: str
    path: Path
    mtime: float
    msg_count: int
    title: str


class SessionSelectionRequired(MewCodeError):
    """恢复目标存在歧义，由交互层让用户选择。"""

    def __init__(self, candidates: list[SessionMeta]) -> None:
        super().__init__("存在多个候选会话，请选择要恢复的会话")
        self.candidates = candidates


class SessionStore:
    """conv.listener 协议实现 + 列表/加载/GC。"""

    def __init__(self, cwd: Path, *, directory: Path | None = None,
                 on_warning=None) -> None:
        self._dir = (
            Path(directory) if directory is not None else Path(cwd) / DIR_NAME
        )
        self.on_warning = on_warning
        self._file: Path | None = None
        self._conv = None
        self.session_id: str | None = None

    # ---- 绑定 ----

    def bind(self, conv) -> None:
        """store → conv 数据引用（history_rebuilt 时回读全量）。"""
        self._conv = conv

    @property
    def path(self) -> Path | None:
        """当前存档位置；子任务用它定位所属主会话。"""
        return self._file

    def new_session(self, *, session_id: str | None = None) -> str:
        self._dir.mkdir(parents=True, exist_ok=True)
        if session_id is not None and (
            not session_id or not all(c.isalnum() or c in "-_" for c in session_id)
        ):
            raise ValueError("会话 ID 无效")
        self.session_id = session_id or _gen_id()
        self._file = self._dir / f"{self.session_id}.jsonl"
        self._file.touch()
        return self.session_id

    def activate(self, path: Path) -> str:
        """切换到已有会话文件，后续消息直接追加到该存档。"""
        target = Path(path).resolve()
        root = self._dir.resolve()
        if not target.is_relative_to(root) or target.suffix != ".jsonl":
            raise ValueError("会话文件路径无效")
        if not target.exists():
            raise FileNotFoundError(target)
        self._file = target
        self.session_id = target.stem
        return self.session_id

    # ---- listener 协议 ----

    def message_added(self, msg: Message) -> None:
        self._append(_msg_to_line(msg))

    def history_rebuilt(self) -> None:
        rows = [_msg_to_line(m) for m in self._conv.messages]
        self._append_many([{
            "t": "compact", "count": len(rows), "sha256": _lines_digest(rows),
        }, *rows])

    def record_event(self, row: dict) -> bool:
        """追加本地运行记录；不作为模型消息或压缩重建内容。"""
        if row.get("t") != "skill":
            raise ValueError("不支持的会话运行记录类型")
        return self._append_many([row])

    def _append(self, obj: dict) -> None:
        self._append_many([obj])

    def _append_many(self, rows: list[dict]) -> bool:
        if self._file is None:
            return False
        try:
            with self._file.open("a", encoding="utf-8") as f:
                f.write("".join(
                    json.dumps(row, ensure_ascii=False) + "\n" for row in rows
                ))
                f.flush()
                os.fsync(f.fileno())
            return True
        except OSError as exc:
            if self.on_warning is not None:
                self.on_warning(f"会话存档写入失败：{exc}")
            return False

    def save_environment(self, snapshot: RepoSnapshot) -> bool:
        """环境基准绑定消息前缀；写入失败不伪装为已持久化。"""
        if self._conv is None:
            raise ValueError("环境保存需要绑定会话历史")
        return self._append_many([{
            "t": "environment", "schema_version": 1,
            "snapshot": snapshot.model_dump(mode="json"),
            "history_count": len(self._conv.messages),
            "history_digest": history_digest(self._conv.messages),
        }])

    def load_environment(self, path: Path) -> RepoSnapshot | None:
        """加载最后一条环境记录；缺基准或历史已重建时返回 None。"""
        from mewcode.context.evidence import RepoSnapshot

        target = Path(path).resolve()
        if (not target.is_relative_to(self._dir.resolve())
                or target.suffix != ".jsonl"):
            raise ValueError("会话文件路径无效")
        latest = None
        for line in target.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("t") == "environment":
                latest = row
        if latest is None:
            return None
        if latest.get("schema_version") != 1:
            raise ValueError("环境基准版本无效")
        snapshot = RepoSnapshot.model_validate(latest.get("snapshot"))
        count = latest.get("history_count")
        if type(count) is not int or count < 0:
            raise ValueError("环境基准缺少有效历史边界")
        messages, _ = self._parse_file(target, strict=True)
        if (len(messages) < count or history_digest(messages[:count])
                != latest.get("history_digest")):
            return None
        return snapshot

    # ---- 读取 ----

    def _parse_file(
        self, path: Path, *, strict: bool = False,
    ) -> tuple[list[Message], int]:
        """读取最后完整压缩批次；精确恢复时透传文件读取异常。"""
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            if strict:
                raise
            return [], 0
        parsed: list[dict] = []
        bad = 0
        for i, line in enumerate(lines):
            try:
                d = json.loads(line)
            except (json.JSONDecodeError, ValueError):
                bad += 1
                continue
            if not isinstance(d, dict):
                bad += 1
                continue
            if d.get("t") in {"compact", "m"}:
                parsed.append(d)
        history = []
        i = 0
        while i < len(parsed):
            row = parsed[i]
            i += 1
            if row.get("t") == "m":
                history.append(row)
                continue
            if "count" not in row:
                history = []  # 旧标记继续按原有协议读取。
                continue
            count = row["count"]
            batch = (
                parsed[i:i + count]
                if type(count) is int and count >= 0 else []
            )
            if (type(count) is int and count >= 0 and len(batch) == count
                    and all(item.get("t") == "m" for item in batch)
                    and _lines_digest(batch) == row.get("sha256")):
                history = batch
                i += count
            else:
                # 批次未写完时保留上次完整历史，跳过残缺批次直到下个标记。
                bad += 1
                while i < len(parsed) and parsed[i].get("t") != "compact":
                    i += 1
        msgs = []
        for index, row in enumerate(history):
            message = _line_to_msg(row)
            if message is None:
                continue
            if message.message_id is None:
                # 旧档使用独立命名空间；重复读取同一旧档仍得到相同 ID。
                digest = _lines_digest([{
                    "path": str(path.resolve()), "index": index, "row": row,
                }])
                message.message_id = f"msg-legacy-{digest}"
            msgs.append(message)
        return msgs, bad

    def list_sessions(self) -> list[SessionMeta]:
        if not self._dir.is_dir():
            return []
        metas: list[SessionMeta] = []
        for p in self._dir.glob("*.jsonl"):
            msgs, _ = self._parse_file(p)
            title = ""
            for m in msgs:
                if m.role != "user":
                    continue
                text = (
                    m.content
                    if isinstance(m.content, str)
                    else next(
                        (b.text for b in m.content if isinstance(b, TextBlock)),
                        "",
                    )
                )
                if text:
                    title = text.replace("\n", " ")[:TITLE_MAX]
                    break
            metas.append(
                SessionMeta(
                    id=p.stem,
                    path=p,
                    mtime=p.stat().st_mtime,
                    msg_count=len(msgs),
                    title=title,
                )
            )
        metas.sort(key=lambda m: (-m.mtime, m.id))
        return metas[:MAX_LIST]

    def load(
        self, ident: str
    ) -> tuple[list[Message], Path, list[str]] | None:
        """按序号或 ID 前缀恢复；存在歧义时抛出候选供交互层选择。"""
        metas = self.list_sessions()
        target: Path | None = None
        if ident.isdigit() and 1 <= int(ident) <= len(metas):
            selected = metas[int(ident) - 1]
            candidates = [m for m in metas if m.mtime == selected.mtime]
            if len(candidates) > 1:
                raise SessionSelectionRequired(candidates)
            target = selected.path
        else:
            # id 前缀匹配（数字前缀如 YYYYMMDD 也走这里）
            candidates = [m for m in metas if m.id.startswith(ident)]
            if len(candidates) > 1:
                raise SessionSelectionRequired(candidates)
            if candidates:
                target = candidates[0].path
        if target is None:
            return None
        return self.load_path(target)

    def load_path(self, path: Path) -> tuple[list[Message], Path, list[str]]:
        """按已关联的精确路径加载，不受主会话列表数量限制。"""
        target = Path(path).resolve()
        if (not target.is_relative_to(self._dir.resolve())
                or target.suffix != ".jsonl"):
            raise ValueError("会话文件路径无效")
        if not target.is_file():
            raise FileNotFoundError(target)
        msgs, bad = self._parse_file(target, strict=True)
        warnings = [f"跳过坏行 {bad} 条"] if bad else []
        msgs, truncated = truncate_dangling(msgs)
        if truncated:
            warnings.append("末尾存在未配对的工具调用，已截断")
        return msgs, target, warnings

    # ---- GC ----

    def gc(self, days: int = GC_DAYS) -> int:
        if not self._dir.is_dir():
            return 0
        cutoff = time.time() - days * 86400
        n = 0
        for p in self._dir.glob("*.jsonl"):
            try:
                if p.stat().st_mtime < cutoff:
                    p.unlink()
                    n += 1
            except OSError:
                continue
        return n
