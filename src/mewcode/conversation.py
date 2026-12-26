"""多轮对话历史管理（仅内存，退出即失）。"""

from __future__ import annotations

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
        self.last_learning_event = ""
        self.listener = listener  # 可选观察者：message_added / history_rebuilt

    def _notify_added(self, m: Message) -> None:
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
        """返回副本，外部修改不影响内部状态。"""
        return list(self._messages)

    def replace_range(
        self, start: int, stop: int, new_messages: list[Message]
    ) -> None:
        """用 new_messages 替换 [start, stop) 区间——摘要层重建历史的唯一入口。"""
        self._messages[start:stop] = list(new_messages)
        self._notify_rebuilt()

    def clear(self) -> None:
        self._messages.clear()
        self.last_learning_event = ""
        self._notify_rebuilt()
