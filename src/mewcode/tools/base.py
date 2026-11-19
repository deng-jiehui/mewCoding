"""工具抽象层：Tool 接口、执行上下文、结构化结果。"""

from __future__ import annotations

import threading
from contextvars import ContextVar
from uuid import uuid4
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Callable

from pydantic import BaseModel

from mewcode.providers.base import ToolSpec

if TYPE_CHECKING:
    from mewcode.context.evidence import EvidenceStore
    from mewcode.permission.engine import AskFn, PermissionEngine


class _NoParams(BaseModel):
    """无参数工具的默认 params_model（裸 BaseModel 不能直接校验/实例化）。"""

    pass


@dataclass
class ToolResult:
    """工具执行的结构化结果；is_error=True 表示失败，content 是错误描述。"""

    content: str
    is_error: bool = False
    exit_code: int | None = None  # 命令真实退出码；未知时不推断执行成功
    raw_content: str | None = None  # 截断前原文，仅供运行时采集证据
    resource_hash: str | None = None  # 文件工具实际读取字节的摘要，不发送给模型


@dataclass
class ToolContext:
    cwd: Path  # 工作目录（启动目录）
    allow_read_only: bool = False  # True 时拒绝一切非 read_only 工具（Plan Mode）
    # 权限系统（Phase 5）：None = 不启用权限管线（测试/极简场景全放行）
    permission: "PermissionEngine | None" = None
    permission_ask: "AskFn | None" = None
    # Skill 白名单（Phase 10）：None = 不收窄；命中集合外的工具在
    # execute 硬拦。is_system_tool 恒豁免（激活入口不被锁死）。
    allowed_tools: "frozenset[str] | None" = None
    # Hook 引擎（Phase 11）：None = 无 hook；tool_pre/tool_post 经此到达
    hooks: "Any | None" = None
    # SubAgent 标记（Phase 12）：子 Agent 身份；主 Agent 为 None。
    # agent 工具据此拦截 fork 再委派。
    subagent_kind: "str | None" = None
    # Fork 兜底标记：fork 种子首条含 <fork_boilerplate> 时置真
    fork_marker: bool = False
    # 手动切后台：前台 agent 等待期间置真 → ESC 语义改为 detach 不取消
    subagent_active: "threading.Event | None" = None
    # ESC 置位 → 前台 agent 等待转后台
    detach_event: "threading.Event | None" = None
    # Worktree 状态（Phase 13）：worktree=当前 wt 路径（None=主仓），
    # worktree_root=进入前的 cwd（exit 恢复目标）
    worktree: "Path | None" = None
    worktree_root: "Path | None" = None
    # 当前 Agent 自己的存储，以及明确回传或继承的证据读取授权。
    evidence_store: "EvidenceStore | None" = None
    evidence_sources: "dict[str, EvidenceStore] | None" = None
    # 运行时授予的额外读取目录；键由授予方管理，清理时撤销。
    read_roots: dict[str, Path] = field(default_factory=dict)
    # 可选本地观察；不改变权限与结果，也不复制工具正文。
    tool_observers: list[Callable[[str, ToolExecution], None]] = field(
        default_factory=list,
    )


@dataclass
class ToolExecution:
    """一次真实执行尝试；begin/start/finish 区分拒绝和实际运行。"""

    context: ToolContext
    name: str
    arguments: dict
    call_id: str | None = None
    tool: Tool | None = None
    started: bool = False
    cancelled: bool = False
    result: ToolResult | None = None
    observations: dict = field(default_factory=dict)
    execution_id: str = field(default_factory=lambda: uuid4().hex)


current_execution: ContextVar[ToolExecution | None] = ContextVar(
    "tool_execution", default=None,
)


class Tool(ABC):
    """统一工具接口：元信息 + 执行方法。

    新增工具 = 继承本类 + registry.register()，Provider/TUI 零改动。
    """

    name: str = ""
    description: str = ""
    # 参数模型：pydantic 生成 JSON Schema 并校验入参；
    # None = 跳过本地校验（如 MCP 远端 schema，原始 arguments 直传 run）
    params_model: type[BaseModel] | None = _NoParams

    # ---- 元信息字段（策略标注）----
    read_only: bool = False               # 只读工具：可并发执行 + Plan Mode 放行
    is_system_tool: bool = False          # 框架内部工具（如未来的 todo）
    should_defer: bool = False            # 延迟加载：不随默认 tools 列表下发
    # 沙箱路径参数名：None = 不走路径沙箱（如 run_command 命令不可静态判定）
    sandbox_path_param: str | None = "path"

    def rule_arg(self, arguments: dict) -> str | None:
        """权限规则匹配值：默认取沙箱路径参数；无则 None（仅 tool(*) 命中）。"""
        param = self.sandbox_path_param
        v = arguments.get(param) if param else None
        return None if v is None else str(v)

    # ---- 行为字段 ----
    timeout: float = 60.0                 # registry.execute 的硬超时（秒）

    @property
    def parameters(self) -> dict:
        """JSON Schema object（由 params_model 自动生成）。"""
        return self.params_model.model_json_schema()

    @abstractmethod
    async def run(self, ctx: ToolContext, **kwargs) -> ToolResult:
        """执行工具。kwargs 为经 params_model 校验后的参数（含默认值）。"""

    def spec(self) -> ToolSpec:
        return ToolSpec(self.name, self.description, self.parameters)
