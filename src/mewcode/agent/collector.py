"""StreamCollector 双路收集器：

推送侧——feed() 把 provider 的 StreamEvent 映射成 AgentEvent 实时抛给 UI；
累积侧——攒出完整响应（正文/工具调用/用量/结束标志）供循环判断与写历史。
"""

from __future__ import annotations

from mewcode.agent.events import (
    AgentEvent,
    TextOut,
    ThinkOut,
    UsageOut,
)
from mewcode.providers.base import (
    Done,
    StreamEvent,
    TextDelta,
    ThinkingDelta,
    ToolCallDone,
)


class StreamCollector:
    def __init__(self) -> None:
        self.parts: list[str] = []          # 正文片段
        self.calls: list[ToolCallDone] = []  # 本轮工具调用（含完整 input）
        self.done = False                    # 是否收到流结束 Done
        self.stop_reason: str | None = None
        self.usage: dict | None = None

    @property
    def text(self) -> str:
        return "".join(self.parts)

    def feed(self, ev: StreamEvent) -> AgentEvent | None:
        """消费一个 provider 事件；返回应推给 UI 的 AgentEvent（无则 None）。"""
        if isinstance(ev, TextDelta):
            self.parts.append(ev.text)
            return TextOut(ev.text)
        if isinstance(ev, ThinkingDelta):
            return ThinkOut(ev.text)
        if isinstance(ev, ToolCallDone):
            self.calls.append(ev)
            return None  # ToolCallStart 由 _execute 在即将执行时发出
        if isinstance(ev, Done):
            self.done = True
            self.stop_reason = ev.stop_reason
            self.usage = ev.usage
            return UsageOut(ev.usage)
        return None
