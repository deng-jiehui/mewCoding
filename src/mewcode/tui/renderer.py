"""流式渲染：StreamEvent → 终端输出。

状态机 None → thinking → text：thinking 段用暗色斜体包框，
正文段默认样式逐字打印。Console 可注入便于测试。
"""

from __future__ import annotations

from rich.console import Console

from mewcode.providers.base import Done, StreamEvent, TextDelta, ThinkingDelta

_THINK_STYLE = "dim italic"
_THINK_HEAD = "╭ thinking"
_THINK_TAIL = "╰─"


class StreamRenderer:
    def __init__(self, console: Console) -> None:
        self._console = console
        self._phase: str | None = None

    def begin(self) -> None:
        """一轮回复开始前调用：重置状态并打印空行分隔。"""
        self._phase = None
        self._console.print()

    def feed(self, event: StreamEvent) -> None:
        if isinstance(event, ThinkingDelta):
            if self._phase != "thinking":
                self._console.print(_THINK_HEAD, style=_THINK_STYLE)
                self._phase = "thinking"
            self._console.print(event.text, style=_THINK_STYLE, end="", markup=False)
        elif isinstance(event, TextDelta):
            if self._phase == "thinking":
                # thinking → text 切换：收尾分隔线，只打印一次
                self._console.print(f"\n{_THINK_TAIL}\n", style=_THINK_STYLE)
            self._phase = "text"
            self._console.print(event.text, end="", markup=False)
        # Done 无需渲染

    def end(self) -> None:
        """一轮结束：补换行。"""
        self._console.print()
