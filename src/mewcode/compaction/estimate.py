"""Token 估算：锚定上次 API usage + 增量按字符估算（不引精确 tokenizer）。"""

from __future__ import annotations

from mewcode.providers.base import (
    Message,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    ReminderBlock,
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

    def observe(self, usage: dict | None, msg_count: int) -> None:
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

    def reset_anchor(self) -> None:
        """摘要重建后锚点作废：退全量估，等下次 observe 再锚。"""
        self.anchor_tokens = None
        self.anchor_len = 0

    def estimate(self, messages: list[Message]) -> int:
        if self.anchor_tokens is None:
            return est_messages(messages)
        base = self.anchor_tokens
        tail = messages[self.anchor_len :]
        return base + est_messages(tail)

    def needs_compact(self, est_total: int, margin: int) -> bool:
        return est_total >= self.context_window - self.max_tokens - margin
