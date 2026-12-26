"""会话存档：JSONL 追加写 + compact 标记 + 恢复修复 + 过期清理。

行协议：{"t":"m",...} 消息行 | {"t":"compact"} 历史重建标记。
标记后逐条重发全量历史 m 行；加载从最后标记之后读。
元信息全靠扫描，无 meta 文件。
"""

from __future__ import annotations

import json
import hashlib
import os
import re
import secrets
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

from mewcode.turn import TurnState

from mewcode.providers.base import (
    Message,
    ReminderBlock,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
)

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
        return {
            "type": "tool_result",
            "tool_use_id": b.tool_use_id,
            "content": b.content,
            "is_error": b.is_error,
        }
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
            d.get("tool_use_id", ""), d.get("content", ""), bool(d.get("is_error"))
        )
    if t == "reminder":
        return ReminderBlock(d.get("text", ""))
    return None


def _msg_to_line(m: Message) -> dict:
    if isinstance(m.content, str):
        content = [{"type": "text", "text": m.content}]
    else:
        content = [j for b in m.content if (j := _block_to_json(b))]
    return {"t": "m", "role": m.role, "content": content}


def _line_to_msg(d: dict) -> Message | None:
    role = d.get("role")
    if role not in ("user", "assistant"):
        return None
    blocks = [b for j in d.get("content", []) if (b := _block_from_json(j))]
    return Message(role, blocks)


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
    archived: bool = False


@dataclass
class SessionHistory:
    messages: list[Message]
    transcript: list[Message]
    title: str = ""
    archived: bool = False
    bad_lines: int = 0


class SessionStore:
    """conv.listener 协议实现 + 列表/加载/GC。"""

    def __init__(self, cwd: Path, state_home: Path | None = None) -> None:
        self._dir = Path(cwd) / DIR_NAME
        workspace = hashlib.sha256(os.fsencode(cwd.resolve())).hexdigest()
        self._turn_dir = (state_home or Path.home()) / ".mewcode" / "turns" / workspace
        self._file: Path | None = None
        self._conv = None
        self.session_id: str | None = None

    # ---- 绑定 ----

    def bind(self, conv) -> None:
        """store → conv 数据引用（history_rebuilt 时回读全量）。"""
        self._conv = conv

    def select(self, ident: str | None) -> None:
        self._file = self._target(ident) if ident else None
        self.session_id = ident

    def new_session(self) -> str:
        self._dir.mkdir(parents=True, exist_ok=True)
        self.session_id = _gen_id()
        self._file = self._dir / f"{self.session_id}.jsonl"
        self._file.touch()
        return self.session_id

    # ---- listener 协议 ----

    def message_added(self, msg: Message) -> None:
        self._append(_msg_to_line(msg))

    def display_message(self, msg: Message) -> None:
        self._append({**_msg_to_line(msg), "t": "display"})

    def save_turn(self, turn: TurnState) -> None:
        if not self.session_id or not (
            turn.changes or turn.omitted or turn.plan or turn.plan_updated or turn.verification
            or turn.coordination.workers
        ):
            return
        directory = self._turn_dir / self.session_id
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        temporary = None
        try:
            with NamedTemporaryFile(dir=directory, mode="w", encoding="utf-8", delete=False) as file:
                temporary = Path(file.name)
                file.write(turn.model_dump_json())
            os.replace(temporary, directory / f"{turn.id}.json")
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)

    def turns(self, ident: str | None = None) -> list[TurnState]:
        ident = ident or self.session_id
        if ident is None:
            return []
        self._target(ident)
        records = []
        for path in (self._turn_dir / ident).glob("*.json"):
            if path.is_symlink():
                continue
            try:
                records.append(TurnState.model_validate_json(path.read_bytes()))
            except (ValueError, OSError):
                continue
        return sorted(records, key=lambda turn: turn.started_at)

    def _delete_turns(self, ident: str) -> None:
        directory = self._turn_dir / ident
        if directory.is_dir() and not directory.is_symlink():
            for path in directory.glob("*.json"):
                path.unlink(missing_ok=True)
            directory.rmdir()

    def history_rebuilt(self) -> None:
        messages = self._conv.messages
        self._append({"t": "compact", "size": len(messages)}, *map(_msg_to_line, messages))

    def _append(self, *objects: dict) -> None:
        if self._file is None:
            return
        try:
            self._write(self._file, *objects)
        except OSError:
            pass  # best-effort：写失败不阻塞对话

    @staticmethod
    def _write(path: Path, *objects: dict) -> None:
        with path.open("a", encoding="utf-8") as f:
            f.write("".join(json.dumps(obj, ensure_ascii=False) + "\n" for obj in objects))
            f.flush()
            os.fsync(f.fileno())

    def _target(self, ident: str) -> Path:
        if not re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{4}", ident):
            raise ValueError("无效的会话标识")
        path = self._dir / f"{ident}.jsonl"
        if path.is_symlink() or not path.is_file():
            raise FileNotFoundError("会话已移动或删除")
        return path

    def read_history(self, ident: str) -> SessionHistory:
        return self._read(self._target(ident))

    def update(self, ident: str, *, title: str | None = None, archived: bool | None = None) -> None:
        record = {"t": "metadata"}
        if title is not None:
            record["title"] = title
        if archived is not None:
            record["archived"] = archived
        self._write(self._target(ident), record)

    def delete(self, ident: str) -> None:
        self._target(ident).unlink()
        self._delete_turns(ident)

    def _parse_file(self, path: Path) -> tuple[list[Message], int]:
        try:
            history = self._read(path)
        except OSError:
            return [], 0
        return history.messages, history.bad_lines

    @staticmethod
    def _read(path: Path) -> SessionHistory:
        history = SessionHistory([], [])
        checkpoint: list[Message] = []
        remaining = 0
        with path.open(encoding="utf-8", errors="replace") as source:
            lines = list(source)
        for line in lines:
            try:
                d = json.loads(line)
                kind = d.get("t")
                if kind == "compact":
                    size = d.get("size")
                    checkpoint = []
                    remaining = size if isinstance(size, int) and size > 0 else 0
                    if not remaining:
                        history.messages.clear()
                        if size is None:
                            history.transcript.clear()
                elif kind == "metadata":
                    if isinstance(d.get("title"), str):
                        history.title = d["title"]
                    if isinstance(d.get("archived"), bool):
                        history.archived = d["archived"]
                elif kind == "display" and (message := _line_to_msg(d)) is not None:
                    history.transcript.append(message)
                elif kind == "m" and (message := _line_to_msg(d)) is not None:
                    if remaining:
                        checkpoint.append(message)
                        remaining -= 1
                        if not remaining:
                            history.messages = checkpoint
                            if not history.transcript:
                                history.transcript.extend(checkpoint)
                    else:
                        history.messages.append(message)
                        history.transcript.append(message)
            except (ValueError, TypeError, AttributeError):
                history.bad_lines += 1
        return history

    def list_sessions(self, *, limit: int | None = MAX_LIST, query: str = "", archived: bool | None = False) -> list[SessionMeta]:
        if not self._dir.is_dir():
            return []
        metas: list[SessionMeta] = []
        for p in self._dir.glob("*.jsonl"):
            if p.is_symlink():
                continue
            try:
                history = self._read(p)
                mtime = p.stat().st_mtime
            except OSError:
                continue
            if archived is not None and archived != history.archived:
                continue
            messages = [(m.role, b.text) for m in history.transcript for b in m.content if isinstance(b, TextBlock) and b.text]
            first = next((text for role, text in messages if role == "user"), "")
            title = history.title or " ".join(first.split())[:TITLE_MAX]
            if query and query.casefold() not in title.casefold() and not any(query.casefold() in text.casefold() for _, text in messages):
                continue
            metas.append(
                SessionMeta(
                    id=p.stem,
                    path=p,
                    mtime=mtime,
                    msg_count=len(history.messages),
                    title=title,
                    archived=history.archived,
                )
            )
        metas.sort(key=lambda m: -m.mtime)
        return metas[:MAX_LIST]

    def load(
        self, ident: str
    ) -> tuple[list[Message], Path, list[str]] | None:
        """ident：列表序号（"1"起）或 id 前缀。返回 (msgs, path, warnings)。"""
        metas = self.list_sessions()
        target: Path | None = None
        if ident.isdigit() and 1 <= int(ident) <= len(metas):
            target = metas[int(ident) - 1].path
        else:
            # id 前缀匹配（数字前缀如 YYYYMMDD 也走这里）
            for m in metas:
                if m.id.startswith(ident):
                    target = m.path
                    break
        if target is None:
            return None
        msgs, bad = self._parse_file(target)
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
                    self._delete_turns(p.stem)
                    n += 1
            except OSError:
                continue
        return n
