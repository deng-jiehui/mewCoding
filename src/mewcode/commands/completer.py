"""Tab 补全：仅行首 / 且无空格时补命令名；隐藏命令不进候选。"""

from __future__ import annotations

from prompt_toolkit.completion import Completer, Completion

from mewcode.commands.registry import CommandRegistry


class CommandCompleter(Completer):
    def __init__(self, registry: CommandRegistry) -> None:
        self._reg = registry

    def get_completions(self, document, complete_event):
        text = document.text_before_cursor
        if not text.startswith("/") or " " in text:
            return
        for cand in self._reg.complete(text):
            yield Completion(cand, start_position=-len(text))
