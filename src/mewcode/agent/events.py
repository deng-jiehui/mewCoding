"""Agent 事件流：AgentLoop 产出、UI 消费，两侧解耦。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Union

from mewcode.tools.base import ToolResult
from mewcode.turn import VerificationOut

StopReason = Literal[
    "completed", "max_iterations", "cancelled", "unknown_tool", "truncated", "error",
    "verification_failed", "verification_skipped",
]


@dataclass(frozen=True)
class TextOut:
    """正文增量（→ UI 渲染）。"""

    text: str


@dataclass(frozen=True)
class ThinkOut:
    """思考增量（→ UI 渲染）。"""

    text: str


@dataclass(frozen=True)
class ToolCallStart:
    """一个工具调用已从流中收齐，即将执行。"""

    id: str
    name: str
    input: dict


@dataclass(frozen=True)
class ToolCallEnd:
    """工具执行完毕（含完整结果，供 UI 摘要与写历史）。"""

    id: str
    name: str
    result: ToolResult


@dataclass(frozen=True)
class RoundStart:
    """第 n 轮 LLM 请求开始（n 从 1 起）。"""

    n: int


@dataclass(frozen=True)
class UsageOut:
    """本轮 token 用量。"""

    usage: dict | None


@dataclass(frozen=True)
class Compacted:
    """压缩动作提示（offload 存盘 / summary 摘要 / snip 丢弃）。"""

    kind: Literal["offload", "summary", "snip", "skip", "retry"]
    detail: str


@dataclass(frozen=True)
class AgentError:
    """可恢复展示的错误信息（ProviderError 等）。"""

    message: str


@dataclass(frozen=True)
class CoordinationOut:
    message: str


@dataclass(frozen=True)
class AgentDone:
    """循环终结；一定是 run() 产出的最后一个事件。"""

    reason: StopReason


AgentEvent = Union[
    TextOut,
    ThinkOut,
    ToolCallStart,
    ToolCallEnd,
    RoundStart,
    UsageOut,
    Compacted,
    AgentError,
    VerificationOut,
    CoordinationOut,
    AgentDone,
]
