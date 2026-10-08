"""流式渲染：StreamEvent → 终端输出。

状态机 None → thinking → text：thinking 段用暗色斜体包框，正文段默认样式逐字打印。
输出走 prompt_toolkit 的 print_formatted_text（Win32 控制台 API，不依赖终端 VT 模式，
避免流式期 ANSI 转义码裸显示）；emit 可注入便于测试。
"""

from __future__ import annotations

from typing import Callable

from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.shortcuts import print_formatted_text
from prompt_toolkit.styles import Style

from mewcode.providers.base import Done, StreamEvent, TextDelta, ThinkingDelta

# 样式名 → prompt_toolkit 样式串
_STYLE = Style.from_dict({"thinking": "italic #888888", "warn": "ansiyellow", "error": "ansired", "dim": "#888888"})

Emit = Callable[[str, str | None], None]


def default_emit(text: str, style: str | None = None) -> None:
    """默认输出：带样式打印片段，不换行。"""
    ft = FormattedText([(f"class:{style}" if style else "", text)])
    print_formatted_text(ft, end="", style=_STYLE)


def emit_line(text: str, style: str | None = None) -> None:
    """打印一整行（带换行），用于提示/错误信息。"""
    default_emit(text + "\n", style)


class StreamRenderer:
    def __init__(self, emit: Emit | None = None) -> None:
        self._emit = emit or default_emit
        self._phase: str | None = None

    def begin(self) -> None:
        """一轮回复开始前调用：重置状态并打印空行分隔。"""
        self._phase = None
        self._emit("\n", None)

    def feed(self, event: StreamEvent) -> None:
        if isinstance(event, ThinkingDelta):
            if self._phase != "thinking":
                self._emit("╭ thinking\n", "thinking")
                self._phase = "thinking"
            self._emit(event.text, "thinking")
        elif isinstance(event, TextDelta):
            if self._phase == "thinking":
                # thinking → text 切换：收尾分隔线，只打印一次
                self._emit("\n╰─\n\n", "thinking")
            self._phase = "text"
            self._emit(event.text, None)
        # Done 无需渲染

    def end(self) -> None:
        """一轮结束：补换行。"""
        self._emit("\n", None)
