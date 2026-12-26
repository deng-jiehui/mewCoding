"""单轮协作进度。证据固定在产生它的上下文位置，不写入持久化历史。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

from mewcode.providers.base import Message, ReminderBlock, TextBlock

_READS = {"read_file", "search_code", "find_files"}


def with_note(message: Message, text: str) -> Message:
    blocks = (
        list(message.content)
        if isinstance(message.content, list)
        else [TextBlock(message.content)]
    )
    return Message("user", [*blocks, ReminderBlock(text)])


@dataclass
class TurnProgress:
    notes: list[tuple[Message, str]] = field(default_factory=list)
    recent: list[set[tuple[str, bytes]]] = field(default_factory=list)
    repeated: set[str] = field(default_factory=set)
    read_rounds: int = 0

    def view(self, messages: list[Message], note: str) -> list[Message]:
        # 只投影在原消息上。被压缩或撤回的消息不能重新带回过期代码。
        view = list(messages)
        if note:
            self.notes.append((messages[-1], note))
        for anchor, text in self.notes:
            for i, message in enumerate(messages):
                if message is anchor:
                    view[i] = with_note(view[i], text)
                    break
        return view

    def observe(self, calls, results):
        self.repeated.clear()
        if any(c.name not in _READS for c in calls):
            self.recent.clear()
            self.read_rounds = 0
            return
        # 只有参数和实际输出均相同才算重复。写操作、结果改变均允许重新检查。
        batch = set()
        for call in calls:
            if output := results.get(call.id):
                data = json.dumps(
                    [call.input, output.is_error, output.content], sort_keys=True
                )
                batch.add((call.name, hashlib.sha256(data.encode()).digest()))
        if batch and any(batch <= previous for previous in self.recent):
            self.repeated.update(name for name, _ in batch)
        self.recent = [*self.recent[-2:], batch]
        self.read_rounds += 1

    def hint(self, editing: bool) -> str:
        lines = []
        if self.repeated:
            lines.append(
                "刚才重复读取了相同内容，没有获得新信息。本轮暂停提供 "
                + "、".join(sorted(self.repeated))
                + "，请利用已有结果或改用其他方法。"
            )
        if editing and self.read_rounds >= 2:
            lines.append(
                "当前仍在调查。如果用户要求实现且已有充分依据，请直接调用编辑工具完成改动，"
                "同步更新调用方与返回值，再按要求验证。若仍有缺口，只补查缺少的事实。"
            )
        return "\n".join(lines)
