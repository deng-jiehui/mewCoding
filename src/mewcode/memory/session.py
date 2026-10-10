"""会话存档：JSONL 追加写 + compact 标记 + 恢复修复 + 过期清理。

行协议：{"t":"m",...} 消息行 | {"t":"compact"} 历史重建标记。
标记后逐条重发全量历史 m 行；加载从最后标记之后读。
元信息全靠扫描，无 meta 文件。
"""

from __future__ import annotations

import json
import os
import secrets
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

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


def _truncate_dangling(msgs: list[Message]) -> tuple[list[Message], bool]:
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


class SessionStore:
    """conv.listener 协议实现 + 列表/加载/GC。"""

    def __init__(self, cwd: Path) -> None:
        self._dir = Path(cwd) / DIR_NAME
        self._file: Path | None = None
        self._conv = None
        self.session_id: str | None = None

    # ---- 绑定 ----

    def bind(self, conv) -> None:
        """store → conv 数据引用（history_rebuilt 时回读全量）。"""
        self._conv = conv

    def new_session(self) -> str:
        self._dir.mkdir(parents=True, exist_ok=True)
        self.session_id = _gen_id()
        self._file = self._dir / f"{self.session_id}.jsonl"
        self._file.touch()
        return self.session_id

    # ---- listener 协议 ----

    def message_added(self, msg: Message) -> None:
        self._append(_msg_to_line(msg))

    def history_rebuilt(self) -> None:
        self._append({"t": "compact"})
        for m in self._conv.messages:
            self._append(_msg_to_line(m))

    def _append(self, obj: dict) -> None:
        if self._file is None:
            return
        try:
            with self._file.open("a", encoding="utf-8") as f:
                f.write(json.dumps(obj, ensure_ascii=False) + "\n")
                f.flush()
                os.fsync(f.fileno())
        except OSError:
            pass  # best-effort：写失败不阻塞对话

    # ---- 读取 ----

    def _parse_file(self, path: Path) -> tuple[list[Message], int]:
        """返回 (有效消息, 坏行数)。从最后 compact 标记之后起读。"""
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return [], 0
        last_mark = -1
        parsed: list[tuple[int, dict]] = []
        bad = 0
        for i, line in enumerate(lines):
            try:
                d = json.loads(line)
            except (json.JSONDecodeError, ValueError):
                bad += 1
                continue
            if d.get("t") == "compact":
                last_mark = i
            elif d.get("t") == "m":
                parsed.append((i, d))
        msgs = [
            m
            for i, d in parsed
            if i > last_mark and (m := _line_to_msg(d)) is not None
        ]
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
        msgs, truncated = _truncate_dangling(msgs)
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
