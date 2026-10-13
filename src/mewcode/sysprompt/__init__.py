"""结构化系统提示：模块拼装 + env + system-reminder 注入。"""

from mewcode.sysprompt.composer import build_system
from mewcode.sysprompt.env import build_env_block
from mewcode.sysprompt.modules import FIXED_MODULES, PromptModule
from mewcode.sysprompt.reminders import (
    PLAN_BRIEF,
    PLAN_FULL,
    REMINDER_FULL_EVERY,
    ChainReminder,
    NoticeReminder,
    PlanModeReminder,
    ReminderPolicy,
    SkillReminder,
)

__all__ = [
    "build_system",
    "build_env_block",
    "FIXED_MODULES",
    "PromptModule",
    "ChainReminder",
    "NoticeReminder",
    "PlanModeReminder",
    "ReminderPolicy",
    "SkillReminder",
    "PLAN_FULL",
    "PLAN_BRIEF",
    "REMINDER_FULL_EVERY",
]
