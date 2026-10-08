"""工具抽象层：Tool 接口、执行上下文、结构化结果。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable

from mewcode.providers.base import ToolSpec

# 确认回调：(工具名, 给人看的展示串) -> 是否允许执行
ConfirmFn = Callable[[str, str], Awaitable[bool]]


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
    parameters: dict = {}  # JSON Schema object
    # 执行前需用户确认（如 run_command）
    requires_confirmation: bool = False
    # registry.execute 的硬超时上限（秒）；工具内部可自行再细分
    timeout: float = 60.0

    def confirm_text(self, arguments: dict) -> str:
        """生成给用户看的确认内容，默认工具名。"""
        return self.name

    @abstractmethod
    async def run(self, ctx: ToolContext, **kwargs) -> ToolResult:
        """执行工具。kwargs 为模型给出的 arguments（已过必填校验）。"""

    def spec(self) -> ToolSpec:
        return ToolSpec(self.name, self.description, self.parameters)
