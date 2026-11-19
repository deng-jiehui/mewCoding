"""Token 估算：锚定上次 API usage + 增量按字符估算（不引精确 tokenizer）。"""

from __future__ import annotations

import hashlib
import json

from mewcode.providers.base import (
    Message,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    ReminderBlock,
    SystemBlock,
    ToolSpec,
)

CHARS_PER_TOKEN = 3  # 中英混合保守估值；安全余量吸收误差


def est_text(s: str) -> int:
    return max(1, len(s) // CHARS_PER_TOKEN)


def est_block(b) -> int:
    if isinstance(b, TextBlock):
        return est_text(b.text)
    if isinstance(b, ToolResultBlock):
        return est_text(b.content)
    if isinstance(b, ToolUseBlock):
        return est_text(b.name) + est_text(str(b.input))
    if isinstance(b, ReminderBlock):
        return est_text(b.text)
    return 4


def est_message(m: Message) -> int:
    if isinstance(m.content, str):
        return est_text(m.content)
    return sum(est_block(b) for b in m.content)


def est_messages(messages: list[Message]) -> int:
    return sum(est_message(m) for m in messages)


def _est_system(system) -> int:
    blocks = [SystemBlock(system)] if isinstance(system, str) else (system or [])
    return sum(est_text(block.text) for block in blocks)


def _est_tools(tools) -> int:
    return est_text(json.dumps([
        {"name": t.name, "description": t.description,
         "parameters": t.parameters}
        if isinstance(t, ToolSpec) else t
        for t in (tools or [])
    ], ensure_ascii=False, sort_keys=True)) if tools else 0


def _fingerprint(messages, *, system=None, tools=None, reminder=None) -> str:
    payload = {
        "messages": [
            {"role": m.role, "content": repr(m.content)}
            for m in messages
        ],
        "system": repr(system),
        "tools": repr(tools),
        "reminder": reminder,
    }
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


class TokenEstimator:
    """est_total = anchor(上次 API 实测) + 锚点后新增消息字符估算。

    估算对象一律为"视图"（冻结替换后的样子），含义=下个请求实际发送量。
    """

    def __init__(
        self, protocol: str, context_window: int, max_tokens: int
    ) -> None:
        self.protocol = protocol
        self.context_window = context_window
        self.max_tokens = max_tokens
        self.anchor_tokens: int | None = None
        self.anchor_len: int = 0  # 锚点覆盖的消息条数
        self.anchor_fingerprint: str | None = None

    def observe(
        self, usage: dict | None, msg_count: int, *, messages=None,
        system=None, tools=None, reminder=None,
    ) -> None:
        """每轮 stream 后调用：usage 锚定 + 记录覆盖条数。"""
        u = usage or {}
        inp = u.get("input_tokens")
        if inp is None:
            return
        if self.protocol == "anthropic":
            # anthropic 的 input_tokens 不含缓存部分，三键相加
            self.anchor_tokens = (
                int(inp)
                + int(u.get("cache_read_input_tokens") or 0)
                + int(u.get("cache_creation_input_tokens") or 0)
            )
        else:
            # openai 的 input_tokens 已含 cached 子集，不可重复加
            self.anchor_tokens = int(inp)
        self.anchor_len = msg_count
        if messages is not None:
            self.anchor_fingerprint = _fingerprint(
                messages[:msg_count], system=system, tools=tools,
                reminder=reminder,
            )
        else:
            self.anchor_fingerprint = None

    def reset_anchor(self) -> None:
        """摘要重建后锚点作废：退全量估，等下次 observe 再锚。"""
        self.anchor_tokens = None
        self.anchor_len = 0
        self.anchor_fingerprint = None

    def estimate(self, messages: list[Message]) -> int:
        if self.anchor_tokens is None:
            return est_messages(messages)
        base = self.anchor_tokens
        tail = messages[self.anchor_len :]
        return base + est_messages(tail)

    def estimate_request(
        self, messages: list[Message], *, system=None, tools=None,
        reminder: str | None = None,
    ) -> int:
        """估算最终请求；动态前缀变化时不复用旧 usage 锚点。"""
        prefix = _est_system(system) + _est_tools(tools)
        if reminder:
            prefix += est_text(reminder)
        current_fp = _fingerprint(
            messages[:self.anchor_len]
            if self.anchor_fingerprint is not None else messages,
            system=system, tools=tools, reminder=reminder,
        )
        if (
            self.anchor_tokens is not None
            and self.anchor_len <= len(messages)
            and (
                self.anchor_fingerprint is None
                or current_fp == self.anchor_fingerprint
            )
        ):
            return self.anchor_tokens + est_messages(messages[self.anchor_len:])
        return prefix + est_messages(messages)

    def remaining_input(self, estimated: int, *, margin: int) -> int:
        return self.context_window - self.max_tokens - margin - estimated

    def needs_compact(self, est_total: int, margin: int) -> bool:
        return est_total >= self.context_window - self.max_tokens - margin
