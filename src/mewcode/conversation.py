"""多轮对话历史管理（仅内存，退出即失）。"""

from __future__ import annotations

from uuid import uuid4

from mewcode.providers.base import (
    ContentBlock,
    Message,
    Role,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
)
from mewcode.providers.base import ToolCallDone  # noqa: F401  # 类型引用


def _is_plain_user(m: Message) -> bool:
    """普通 user 文本消息（非 tool_result 载荷）。"""
    if m.role != "user":
        return False
    if isinstance(m.content, list):
        return not any(isinstance(b, ToolResultBlock) for b in m.content)
    return True


def align_seed(msgs: list[Message], n: int) -> list[Message]:
    """末 N 条向前扩展到干净边界：切片首条须为普通 user 文本。

    防悬空 tool_result（assistant tool_use 被切掉）与首条非 user。
    供 skill fork / subagent fork 的种子截取共用。
    """
    if n <= 0 or not msgs:
        return []
    seed = list(msgs[-n:])
    i = len(msgs) - len(seed)
    while i > 0 and not _is_plain_user(seed[0]):
        i -= 1
        seed.insert(0, msgs[i])
    return seed


class Conversation:
    def __init__(self, listener=None) -> None:
        self._messages: list[Message] = []
        self._next_message_id = 0
        self._legacy_history = False
        self.listener = listener  # 可选观察者：message_added / history_rebuilt

    def _assign_ids(self, messages: list[Message]) -> None:
        """沿用恢复的来源 ID；新消息只递增，压缩不回收编号。"""
        for message in messages:
            ident = message.message_id or ""
            if ident.startswith("msg-legacy-"):
                self._legacy_history = True
            if ident.startswith("msg-") and ident[4:].isdigit():
                self._next_message_id = max(
                    self._next_message_id, int(ident[4:]) + 1,
                )
        for message in messages:
            if message.message_id is None:
                message.message_id = (
                    f"msg-new-{uuid4().hex}" if self._legacy_history
                    else f"msg-{self._next_message_id}"
                )
                self._next_message_id += 1

    def _notify_added(self, m: Message) -> None:
        self._assign_ids(self._messages)
        if self.listener is not None:
            self.listener.message_added(m)

    def _notify_rebuilt(self) -> None:
        if self.listener is not None:
            self.listener.history_rebuilt()

    def add(self, role: Role, content: "str | list[ContentBlock]") -> None:
        m = Message(role, content)
        self._messages.append(m)
        self._notify_added(m)

    def add_assistant(
        self, text: str, tool_calls: list[ToolCallDone] | None = None
    ) -> None:
        """助手消息：正文 + （可选的）工具调用块。"""
        blocks: list[ContentBlock] = []
        if text:
            blocks.append(TextBlock(text))
        for c in tool_calls or []:
            blocks.append(ToolUseBlock(c.id, c.name, c.input))
        m = Message("assistant", blocks if blocks else "")
        self._messages.append(m)
        self._notify_added(m)

    def add_tool_results(self, results: list[ToolResultBlock]) -> None:
        """工具结果回灌：以 user 角色装 ToolResultBlock（anthropic 约定；
        openai 序列化时展开为 role:"tool" 消息）。"""
        m = Message("user", list(results))
        self._messages.append(m)
        self._notify_added(m)

    @property
    def messages(self) -> list[Message]:
        """返回列表浅副本；消息对象仍共享，来源 ID 按需补齐。"""
        self._assign_ids(self._messages)
        return list(self._messages)

    def replace_range(
        self, start: int, stop: int, new_messages: list[Message]
    ) -> None:
        """用 new_messages 替换 [start, stop) 区间——摘要层重建历史的唯一入口。"""
        self._assign_ids(self._messages)
        self._assign_ids(new_messages)
        self._messages[start:stop] = list(new_messages)
        self._notify_rebuilt()

    def clear(self) -> None:
        self._messages.clear()
        self._notify_rebuilt()
