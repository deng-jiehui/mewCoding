"""Provider 抽象层：统一消息与流式事件类型。

新增后端只需实现 Provider.stream 并在 factory 注册，
TUI / 会话层对协议细节零感知。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import AsyncIterator, Literal, Union

Role = Literal["user", "assistant"]


@dataclass
class Message:
    role: Role
    content: str


@dataclass(frozen=True)
class ThinkingDelta:
    """思考内容增量（anthropic extended thinking / openai reasoning_content）。"""

    text: str


@dataclass(frozen=True)
class TextDelta:
    """正文增量。"""

    text: str


@dataclass(frozen=True)
class Done:
    """流正常结束；一轮响应的最后一个事件。"""

    stop_reason: str | None
    usage: dict | None


StreamEvent = Union[ThinkingDelta, TextDelta, Done]
# 说明：协议级错误不走事件流，直接抛 ProviderError，错误路径更直白


class Provider(ABC):
    """LLM 后端统一接口：流式产出一轮回复的事件序列。"""

    @abstractmethod
    def stream(
        self,
        messages: list[Message],
        *,
        system: str | None = None,
    ) -> AsyncIterator[StreamEvent]:
        """异步生成器：依次 yield ThinkingDelta/TextDelta，最后 yield Done。"""
