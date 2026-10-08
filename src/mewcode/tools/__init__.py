"""工具系统公共符号与默认注册中心。"""

from mewcode.tools.base import ConfirmFn, Tool, ToolContext, ToolResult
from mewcode.tools.command import RunCommandTool
from mewcode.tools.file_tools import EditFileTool, ReadFileTool, WriteFileTool
from mewcode.tools.registry import MAX_BYTES, MAX_LINES, ToolRegistry, truncate
from mewcode.tools.search import FindFilesTool, SearchCodeTool

__all__ = [
    "ConfirmFn",
    "Tool",
    "ToolContext",
    "ToolResult",
    "ToolRegistry",
    "truncate",
    "MAX_LINES",
    "MAX_BYTES",
    "default_registry",
]


def default_registry() -> ToolRegistry:
    """注册六个内置工具的默认注册中心。"""
    r = ToolRegistry()
    for t in (
        ReadFileTool(),
        WriteFileTool(),
        EditFileTool(),
        RunCommandTool(),
        FindFilesTool(),
        SearchCodeTool(),
    ):
        r.register(t)
    return r
