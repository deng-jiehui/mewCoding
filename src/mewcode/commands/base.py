"""命令基础：元数据模型、UI 适配层 Protocol、业务依赖包。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Awaitable, Callable, Literal, Protocol

from mewcode.errors import MewCodeError

if TYPE_CHECKING:
    from mewcode.compaction import Compactor
    from mewcode.config import Config
    from mewcode.conversation import Conversation
    from mewcode.memory.notes import NoteStore
    from mewcode.memory.session import SessionStore
    from mewcode.permission import PermissionEngine
    from mewcode.providers.base import Provider
    from mewcode.skills.manager import SkillManager
    from mewcode.subagent.manager import BackgroundManager
    from mewcode.tools.base import ToolContext
    from mewcode.turn import TurnState

CommandKind = Literal["local", "ui", "prompt"]


class CommandConflictError(MewCodeError):
    """注册阶段检测到名称/别名冲突——启动期必须炸，不留到运行时。"""


@dataclass(frozen=True)
class Command:
    """一条斜杠命令的注册元数据 + 处理函数。"""

    name: str                                    # 主名，小写
    handler: Callable[["CommandHost", str], Awaitable[None]]
    kind: CommandKind                            # local | ui | prompt（分类标注）
    desc: str                                    # /help 一行描述
    usage: str = ""                              # 用法示例
    aliases: tuple[str, ...] = ()
    arg_hint: str = ""                           # 参数提示
    hidden: bool = False                         # 不进补全与 /help


class CommandHost(Protocol):
    """UI 适配层：命令 handler 只依赖它，不绑 prompt_toolkit/rich。"""

    def show(self, text: str, level: str = "info") -> None:
        """显示一行消息（level: info/dim/warn/error）。"""
        ...

    async def send_prompt(self, text: str, *, turn: "TurnState | None" = None) -> None:
        """把文本当用户输入送进对话（走 ask() 完整通道）。"""
        ...

    def set_plan(self, on: bool) -> None:
        """切换计划模式。"""
        ...

    def status_info(self) -> dict:
        """状态栏/查询用信息：model/protocol/session_id/msg_count/est。"""
        ...

    def refresh_toolbar(self) -> None:
        """刷新状态栏（模式切换后调用）。"""
        ...

    def quit(self) -> None:
        """请求退出 REPL。"""
        ...


@dataclass
class CommandEnv:
    """注册时注入的业务依赖（可选项为禁用态 None）。

    compactor 可被 /clear 重建——ask() 每次从 env 读取，不用缓存引用。
    """

    conv: "Conversation"
    compactor: "Compactor"
    provider: "Provider"
    config: "Config"
    permission: "PermissionEngine | None" = None
    session_store: "SessionStore | None" = None
    note_store: "NoteStore | None" = None
    # Phase 10：skill 激活态管理 + fork 用 ctx 模板（app.py 装配后填）
    skill_manager: "SkillManager | None" = None
    tool_ctx: "ToolContext | None" = None
    # Phase 12：后台子 Agent 任务表（/tasks）
    task_manager: "BackgroundManager | None" = None
