"""Conversation 单测。"""

from mewcode.conversation import Conversation
from mewcode.providers.base import Message


def test_add_and_order():
    c = Conversation()
    c.add("user", "你好")
    c.add("assistant", "你好！")
    assert c.messages == [Message("user", "你好"), Message("assistant", "你好！")]


def test_messages_returns_copy():
    c = Conversation()
    c.add("user", "hi")
    c.messages.append(Message("user", "篡改"))
    assert len(c.messages) == 1


def test_clear():
    c = Conversation()
    c.add("user", "hi")
    c.clear()
    assert c.messages == []
