"""更新可恢复的当前任务进度。"""

from pydantic import BaseModel, Field

from mewcode.turn import PlanStep
from mewcode.tools.base import Tool, ToolContext, ToolResult


class UpdatePlanParams(BaseModel):
    steps: list[PlanStep] = Field(max_length=20)


class UpdatePlanTool(Tool):
    name = "update_plan"
    description = "记录当前任务的待办和完成情况。传入完整步骤列表，空列表清除计划。"
    params_model = UpdatePlanParams
    sandbox_path_param = None

    async def run(self, ctx: ToolContext, steps: list[dict]) -> ToolResult:
        if ctx.turn is None:
            return ToolResult("当前工具执行没有任务记录", is_error=True)
        ctx.turn.plan = [PlanStep.model_validate(step) for step in steps]
        ctx.turn.plan_updated = True
        return ToolResult(ctx.turn.plan_text() or "任务计划已清空")
