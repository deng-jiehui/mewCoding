"""多轮对话历史管理（仅内存，退出即失）。"""

from __future__ import annotations

from mewcode.providers.base import Message, Role


class Conversation:
    def __init__(self) -> None:
        self._messages: list[Message] = []

    def add(self, role: Role, content: str) -> None:
        self._messages.append(Message(role, content))

    @property
    def messages(self) -> list[Message]:
        """返回副本，外部修改不影响内部状态。"""
        return list(self._messages)

    def clear(self) -> None:
        self._messages.clear()
