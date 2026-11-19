"""Provider 抽象层：统一消息与流式事件类型。

新增后端只需实现 Provider.stream 并在 factory 注册，
TUI / 会话层对协议细节零感知。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import AsyncIterator, Literal, Union

Role = Literal["user", "assistant"]


# ---- 消息内容块（provider 各自翻译成自家 API 格式）----


@dataclass
class TextBlock:
    text: str


@dataclass
class ToolUseBlock:
    """模型发起的工具调用（assistant 消息内）。"""

    id: str
    name: str
    input: dict


@dataclass
class ToolResultBlock:
    """工具执行结果（装在 user 角色消息里回灌）。"""

    tool_use_id: str
    content: str
    is_error: bool = False
    # 统一证据链的可选引用；旧消息没有该字段时仍按原协议读取。
    evidence_id: str | None = None


@dataclass
class ReminderBlock:
    """system-reminder：系统补充指令，经消息通道注入（不进缓存前缀）。"""

    text: str


ContentBlock = Union[TextBlock, ToolUseBlock, ToolResultBlock, ReminderBlock]


def reminder_text(text: str) -> str:
    """ReminderBlock 的序列化文本形态。"""
    return f"<system-reminder>\n{text}\n</system-reminder>"


@dataclass
class Message:
    role: Role
    content: "str | list[ContentBlock]"  # str 简写等价 [TextBlock(str)]
    # 仅供来源追踪与 JSONL 恢复，不进入供应商请求。
    message_id: str | None = field(default=None, compare=False, repr=False)


# ---- 流式事件 ----


@dataclass(frozen=True)
class ThinkingDelta:
    """思考内容增量（anthropic extended thinking / openai reasoning_content）。"""

    text: str


@dataclass(frozen=True)
class TextDelta:
    """正文增量。"""

    text: str


@dataclass(frozen=True)
class ToolCallDone:
    """一个工具调用块流式收齐（参数 JSON 碎片已拼接还原）。"""

    id: str
    name: str
    input: dict


@dataclass(frozen=True)
class Done:
    """流正常结束；一轮响应的最后一个事件。"""

    stop_reason: str | None
    usage: dict | None


StreamEvent = Union[ThinkingDelta, TextDelta, ToolCallDone, Done]
# 说明：协议级错误不走事件流，直接抛 ProviderError，错误路径更直白


@dataclass(frozen=True)
class ToolSpec:
    """中性工具描述；provider 各自翻译成自家 API 格式。"""

    name: str
    description: str
    parameters: dict  # JSON Schema object


@dataclass(frozen=True)
class SystemBlock:
    """系统提示块。cache=True 表示内容稳定，可进缓存前缀。"""

    text: str
    cache: bool = False


def normalize_system(system: "str | list[SystemBlock] | None") -> list[SystemBlock]:
    """统一 system 入参：str → 单块（不缓存）；list → 原样。"""
    if system is None:
        return []
    if isinstance(system, str):
        return [SystemBlock(system)]
    return system


class Provider(ABC):
    """LLM 后端统一接口：流式产出一轮回复的事件序列。"""

    @abstractmethod
    def stream(
        self,
        messages: list[Message],
        *,
        system: "str | list[SystemBlock] | None" = None,
        tools: list[ToolSpec] | None = None,
    ) -> AsyncIterator[StreamEvent]:
        """异步生成器：依次 yield ThinkingDelta/TextDelta/ToolCallDone，最后 yield Done。"""
