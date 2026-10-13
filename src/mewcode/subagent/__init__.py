"""SubAgent 系统：定义式/Fork 子 Agent、后台任务管理。"""

from mewcode.subagent.model import AgentRole, parse_role, scan
from mewcode.subagent.manager import BackgroundManager, TaskInfo
from mewcode.subagent.runner import (
    RunnerDeps,
    SubAgentHandle,
    launch_fork,
    launch_role,
    run_once,
)

__all__ = [
    "AgentRole",
    "parse_role",
    "scan",
    "BackgroundManager",
    "TaskInfo",
    "RunnerDeps",
    "SubAgentHandle",
    "launch_fork",
    "launch_role",
    "run_once",
]
