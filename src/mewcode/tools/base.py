"""工具抽象层：Tool 接口、执行上下文、结构化结果。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable, Literal

from pydantic import BaseModel

from mewcode.providers.base import ToolSpec

# 确认回调：(工具名, 给人看的展示串) -> 是否允许执行
ConfirmFn = Callable[[str, str], Awaitable[bool]]

# 工具分类：read 只读 / write 写文件 / execute 执行命令（权限策略消费此字段）
ToolCategory = Literal["read", "write", "execute"]


class _NoParams(BaseModel):
    """无参数工具的默认 params_model（裸 BaseModel 不能直接校验/实例化）。"""

    pass


@dataclass
class ToolResult:
    """工具执行的结构化结果；is_error=True 表示失败，content 是错误描述。"""

    content: str
    is_error: bool = False


@dataclass
class ToolContext:
    cwd: Path  # 工作目录（启动目录）
    confirm: ConfirmFn | None = None


class Tool(ABC):
    """统一工具接口：元信息 + 执行方法。

    新增工具 = 继承本类 + registry.register()，Provider/TUI 零改动。
    """

    name: str = ""
    description: str = ""
    # 参数模型：pydantic 生成 JSON Schema 并校验入参
    params_model: type[BaseModel] = _NoParams

    # ---- 元信息字段（策略标注，供后续阶段消费）----
    category: ToolCategory = "read"       # read / write / execute
    is_concurrency_safe: bool = False     # 可与其他工具并行执行（Phase 3+）
    is_system_tool: bool = False          # 框架内部工具（如未来的 todo）
    should_defer: bool = False            # 延迟加载：不随默认 tools 列表下发

    # ---- 行为字段 ----
    requires_confirmation: bool = False   # 执行前需用户确认（如 run_command）
    timeout: float = 60.0                 # registry.execute 的硬超时（秒）

    @property
    def parameters(self) -> dict:
        """JSON Schema object（由 params_model 自动生成）。"""
        return self.params_model.model_json_schema()

    def confirm_text(self, arguments: dict) -> str:
        """生成给用户看的确认内容，默认工具名。"""
        return self.name

    @abstractmethod
    async def run(self, ctx: ToolContext, **kwargs) -> ToolResult:
        """执行工具。kwargs 为经 params_model 校验后的参数（含默认值）。"""

    def spec(self) -> ToolSpec:
        return ToolSpec(self.name, self.description, self.parameters)
