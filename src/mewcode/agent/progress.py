"""单轮协作进度。证据固定在产生它的上下文位置，不写入持久化历史。"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field

from mewcode.providers.base import Message, ReminderBlock, TextBlock
from mewcode.tools.diagnostics import failure_hint

_READS = {"read_file", "search_code", "find_files"}

_CHANGE_CLAIM = re.compile(
    r"(?:已(?:经)?(?:成功|完成)?(?:对[^。！？\n，,]{1,100}?)?"
    r"(?:修改|更改|改动|调整|更新|修复|重构|写入|创建|新增|替换|删除|实现并验证)"
    r"|(?:修改|修复|编辑|写入)完毕)"
    r"|\b(?:(?:I|we)(?:'ve| have)?|(?:has|have) been)\s+(?:successfully\s+)?"
    r"(?:updated|modified|fixed|edited|rewritten|changed|created|deleted|implemented)\b",
    re.IGNORECASE,
)


_COMMAND_CLAIM = re.compile(
    r"已(?:经)?(?:成功)?(?:调用|执行|运行|跑过)\s*[^，。！？\n,]{0,32}"
    r"(?:命令|测试|验证|检查|run_command|check|pytest|unittest)"
    r"|\b(?:I|we)(?:'ve| have)?\s+(?:ran|run|executed)\s+"
    r"(?:the |all )?(?:tests?|checks?|pytest|unittest|npm test)\b",
    re.IGNORECASE,
)


def claims_change(text: str, *, command_attempted: bool = False) -> bool:
    """仅拦截明确的实施声明。引用、否定、已有状态和待确认方案都不应驱动写操作。"""
    fence = ""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith(("~~~", "```")):
            if not fence:
                fence = line[:3]
            elif line.startswith(fence):
                fence = ""
            continue
        if fence or line.startswith((">", "“", '"')) or line.endswith(("?", "？")):
            continue
        for sentence in re.split(r"[。！？!?；;]", line):
            claim = _CHANGE_CLAIM.search(sentence)
            if not claim and not command_attempted:
                claim = _COMMAND_CLAIM.search(sentence)
            if claim and not re.search(
                r"不|未|无法|无需|避免|原本|原先|用户|此前|之前|上次|如果|假设|"
                r"是否|假如|例如|确认后|建议|假装|声称|已有|已存在|^引用"
                r"|\b(?:not|never|previously|already|if|example|before|unless)\b",
                sentence[: claim.start()],
                re.IGNORECASE,
            ):
                return True
    return False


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
    failed: set[str] = field(default_factory=set)
    command_failed: bool = False
    correction_sent: bool = False
    only_read: bool = True
    command_attempted: bool = False
    diagnosis: str = ""

    def needs_action(
        self, editing: bool, remaining: int, *, repairing: bool = False
    ) -> bool:
        if not editing or remaining < 2:
            return False
        if self.failed:
            return self.command_failed and self.failed == {"run_command"}
        return repairing or self.read_rounds >= 2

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
        self.failed = {
            c.name
            for c in calls
            if c.id in results
            and (results[c.id].is_error or results[c.id].exit_code not in (None, 0))
        }
        if self.failed or any(c.name not in _READS for c in calls):
            self.only_read = False
        self.command_attempted |= any(c.name == "run_command" for c in calls)
        self.command_failed = any(
            c.name == "run_command"
            and c.id in results
            and results[c.id].executed
            and results[c.id].exit_code not in (None, 0)
            for c in calls
        )
        self.diagnosis = ""
        if self.command_failed:
            for call in reversed(calls):
                result = results.get(call.id)
                if (
                    call.name == "run_command"
                    and result
                    and result.executed
                    and result.exit_code not in (None, 0)
                ):
                    self.diagnosis = failure_hint(result.content)
                    if self.diagnosis:
                        break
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

    def hint(self, editing: bool, remaining: int | None = None) -> str:
        lines = []
        if self.repeated:
            lines.append(
                "刚才重复读取了相同内容，没有获得新信息。本轮暂停提供 "
                + "、".join(sorted(self.repeated))
                + "，请利用已有结果或改用其他方法。"
            )
        can_act = editing and (remaining is None or remaining > 1)
        if can_act and "edit_file" in self.failed:
            lines.append(
                "编辑失败。先看工具错误，原文不匹配时先重读最新文件，可用 start_line 和 end_line 精确替换已读的整行，保留缩进。"
                "权限拒绝时不要尝试绕过。"
            )
        if can_act and "run_command" in self.failed:
            if self.diagnosis:
                lines.append(self.diagnosis)
            lines.append(
                "命令失败。根据错误定位原因，有依据时直接调用编辑工具修复，再验证。"
                "不要在回复中粘贴代码代替修改。若权限不足请说明，不能声称已通过。"
            )
        if editing and remaining is not None and remaining <= 3:
            lines.append(
                f"含当前回复剩余 {remaining} 次主任务请求。"
                + (
                    "请简述已完成的修改、实际验证结果和待办，不再重复查找。"
                    if remaining <= 1
                    else "优先完成关键改动和验证，留一次回复交付结果，避免长篇复述计划。"
                )
            )
        if editing and self.read_rounds >= 2 and (remaining is None or remaining > 1):
            lines.append(
                "当前仍在调查。如果用户要求实现且已有充分依据，请直接调用编辑工具完成改动，"
                "同步更新调用方与返回值，再按要求验证。若仍有缺口，只补查缺少的事实。"
            )
        return "\n".join(lines)
