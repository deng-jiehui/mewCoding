"""工具系统公共符号与默认注册中心。"""

from mewcode.config import WebSearchConfig
from mewcode.tools.base import Tool, ToolContext, ToolResult
from mewcode.tools.command import RunCommandTool
from mewcode.tools.file_tools import EditFileTool, ReadFileTool, WriteFileTool
from mewcode.tools.plan import UpdatePlanTool
from mewcode.tools.registry import MAX_BYTES, MAX_LINES, ToolRegistry, truncate
from mewcode.tools.search import FindFilesTool, SearchCodeTool
from mewcode.tools.web_search import WebSearchTool

__all__ = [
    "Tool",
    "ToolContext",
    "ToolResult",
    "ToolRegistry",
    "truncate",
    "MAX_LINES",
    "MAX_BYTES",
    "default_registry",
]


def default_registry(web_search: WebSearchConfig | None = None) -> ToolRegistry:
    """注册内置工具，按配置启用网页搜索。"""
    r = ToolRegistry()
    for t in (
        ReadFileTool(),
        WriteFileTool(),
        EditFileTool(),
        RunCommandTool(),
        FindFilesTool(),
        SearchCodeTool(),
        UpdatePlanTool(),
    ):
        r.register(t)
    if web_search is not None:
        r.register(WebSearchTool(web_search))
    return r
