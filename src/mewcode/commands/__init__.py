"""斜杠命令：注册中心 + 解析分发 + UI 适配层（命令不碰 TUI 细节）。"""

from mewcode.commands.base import (
    Command,
    CommandConflictError,
    CommandEnv,
    CommandHost,
    CommandKind,
)
from mewcode.commands.registry import CommandRegistry, dispatch, parse

__all__ = [
    "Command",
    "CommandConflictError",
    "CommandEnv",
    "CommandHost",
    "CommandKind",
    "CommandRegistry",
    "dispatch",
    "parse",
]
