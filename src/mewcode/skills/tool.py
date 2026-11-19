"""skill 内置工具：模型激活或退出 Skill 的入口。

is_system_tool=True 标记其为框架内部工具；白名单集合里始终含 "skill"
（manager.allowed() 保证），激活入口不会被白名单锁死。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from mewcode.skills.manager import SkillManager
from mewcode.tools.base import Tool, ToolContext, ToolResult


class _Params(BaseModel):
    name: str
    args: str = ""
    operation: Literal["activate", "deactivate"] = "activate"
    refresh: bool = False


class SkillTool(Tool):
    name = "skill"
    description = (
        "激活指定 Skill 并按其 SOP 指令执行。"
        "name 为系统提示中列出的可用 skill 名；args 为传给 SOP 的参数。"
        "operation 默认为 activate；完成或不再需要时可用 deactivate 单独退出，"
        "停止后续 SOP 注入并移除专属工具，历史消息与证据保留。"
        "shared 已激活且参数、版本和执行目录未变时复用准备结果；"
        "需要重新准备时设置 refresh=true。fork 每次独立执行。"
    )
    is_system_tool = True
    sandbox_path_param = None
    params_model = _Params

    def __init__(self, manager: SkillManager) -> None:
        self._manager = manager

    async def run(
        self, ctx: ToolContext, name: str, args: str = "",
        operation: Literal["activate", "deactivate"] = "activate",
        refresh: bool = False,
    ) -> ToolResult:
        if operation == "deactivate":
            _, message = self._manager.deactivate(name)
            ctx.allowed_tools = self._manager.allowed()
            return ToolResult(message)
        skill, msg = await self._manager.activate(
            name, args, ctx=ctx, origin="tool", refresh=refresh,
        )
        if skill is None:
            return ToolResult(msg, is_error=True)
        if skill.stub.mode == "fork":
            # fork：独立对话跑完，摘要作 tool_result 回流主历史
            summary = await self._manager.run_fork(skill, args, ctx)
            return ToolResult(f"[skill {name} 独立执行结果]\n{summary}")
        # shared：SOP 随 reminder 钉上下文，结果里附渲染版立即生效
        return ToolResult(f"{msg}\n\n# SOP（已渲染）\n{skill.render(args)}")
