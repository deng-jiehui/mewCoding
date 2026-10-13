"""system-reminder：运行中按轮次注入的补充指令。

走消息通道（不污染缓存的前缀），由 AgentLoop 在每轮 stream 前
拼进末条 user 消息尾部。序列化形态：<system-reminder>...</system-reminder>。
"""

from __future__ import annotations

from typing import Protocol

# 会话级开关指令的注入节奏：首轮 + 每满 N 轮重发完整版
REMINDER_FULL_EVERY = 5

PLAN_FULL = (
    "当前处于 PLAN MODE（计划模式）：\n"
    "- 你只能使用只读工具了解代码库；禁止修改文件、禁止执行命令。\n"
    "- 深入理解任务后，输出一个分步实施计划供用户确认，不要实际执行。\n"
    "- 用户输入 /do 退出计划模式后，再按计划实施。"
)

PLAN_BRIEF = "PLAN MODE 生效中：仅只读工具，输出计划不执行。"


class ReminderPolicy(Protocol):
    """注入策略接口：AgentLoop 每轮调用，返回本论注入文本或 None。"""

    def reminder_for(self, round_in_session: int) -> str | None: ...


class PlanModeReminder:
    """Plan Mode 注入策略：跨 run() 累计轮次。"""

    def __init__(self) -> None:
        self._round = 0

    def reminder_for(self, _round_in_session: int) -> str | None:
        self._round += 1
        if self._round == 1 or self._round % REMINDER_FULL_EVERY == 0:
            return PLAN_FULL
        return PLAN_BRIEF


class ChainReminder:
    """组合多个注入策略：各非 None 文本按序拼接，全 None → None。"""

    def __init__(self, policies) -> None:
        self._policies = [p for p in policies if p is not None]

    def reminder_for(self, round_in_session: int) -> str | None:
        parts = [
            t for p in self._policies
            if (t := p.reminder_for(round_in_session))
        ]
        return "\n\n".join(parts) or None


class SkillReminder:
    """激活 Skill 的 SOP 注入策略：每轮全量（不走 FULL/BRIEF 节奏）。"""

    def __init__(self, manager) -> None:
        self._manager = manager

    def reminder_for(self, _round_in_session: int) -> str | None:
        return self._manager.rendered_sops()


class NoticeReminder:
    """后台任务通知注入通道：<task-notification> 队列攒到下轮，消费即清。"""

    def __init__(self, manager) -> None:
        self._manager = manager

    def reminder_for(self, _round_in_session: int) -> str | None:
        q = self._manager.notices
        if not q:
            return None
        parts = list(q)
        q.clear()
        return "\n\n".join(parts)
