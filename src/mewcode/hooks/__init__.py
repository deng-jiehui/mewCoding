"""Hook 系统：事件+条件+动作，生命周期关键点挂自动化动作。"""

from mewcode.hooks.cond import Atom, Cond, CondError, compile_if
from mewcode.hooks.model import (
    ACTION_TYPES,
    EVENTS,
    Action,
    Hook,
    HookLoadError,
    load_files,
)

__all__ = [
    "ACTION_TYPES",
    "EVENTS",
    "Action",
    "Atom",
    "Cond",
    "CondError",
    "Hook",
    "HookLoadError",
    "compile_if",
    "load_files",
]
