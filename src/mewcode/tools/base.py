"""工具抽象层：Tool 接口、执行上下文、结构化结果。"""

from __future__ import annotations

import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel

from mewcode.providers.base import ToolSpec
from mewcode.runtime import RunContext, SessionContext

if TYPE_CHECKING:
    from mewcode.permission.engine import AskFn, PermissionEngine
    from mewcode.tools.spans import ReadSpan
    from mewcode.turn import TurnState


class _NoParams(BaseModel):
    """无参数工具的默认 params_model（裸 BaseModel 不能直接校验/实例化）。"""

    pass


@dataclass
class ToolResult:
    """工具执行的结构化结果；is_error=True 表示失败，content 是错误描述。"""

    content: str
    is_error: bool = False
    exit_code: int | None = None
    executed: bool = False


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
    turn: "TurnState | None" = None
    session: SessionContext = field(default_factory=SessionContext)
    run: RunContext | None = None
    read_spans: dict[Path, ReadSpan] = field(default_factory=dict, repr=False)
    # 批次里的读取回执要到下一次请求才可见。仅在混合读取和编辑时保存原凭据。
    visible_reads: dict[Path, ReadSpan] | None = field(default=None, repr=False)
    # 仅在本机定义替换或可信验收的修改任务中预检，普通分步编辑不受限。
    syntax_guard: Literal["definition", "verified"] | None = None
    # 主任务本机推理时约束大页回执，不更改读取范围与行号规则。
    compact_reads: bool = False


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
    may_change_workspace: bool = False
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
    timeout: float | None = 60.0                 # registry.execute 的硬超时（秒）

    @property
    def parameters(self) -> dict:
        """JSON Schema object（由 params_model 自动生成）。"""
        return self.params_model.model_json_schema()

    @abstractmethod
    async def run(self, ctx: ToolContext, **kwargs) -> ToolResult:
        """执行工具。kwargs 为经 params_model 校验后的参数（含默认值）。"""

    def spec(self) -> ToolSpec:
        return ToolSpec(self.name, self.description, self.parameters)
