"""摘要调用专用候选工具；不注册到主子 Agent 的任务工具列表。"""

from __future__ import annotations

import json

from mewcode.context.model import NonBlank, RequirementChange, _FrozenModel
from mewcode.context.policy import SummaryCandidate, parse_summary_output
from mewcode.context.state import StateChanges
from mewcode.providers.base import ToolCallDone, ToolSpec


class _ContractGroup(_FrozenModel):
    source_id: NonBlank
    changes: tuple[RequirementChange, ...]


class _ContractSubmission(_FrozenModel):
    contract_changes: tuple[_ContractGroup, ...]


class _StateSubmission(_FrozenModel):
    summary: NonBlank
    state_changes: StateChanges


def summary_tools() -> list[ToolSpec]:
    """复用现有模型生成 schema，避免提示词另写一套字段规范。"""
    return [
        ToolSpec(
            "update_contract",
            "提交已压缩消息范围内的合同变更候选。必须调用一次；"
            "没有变更也要提交 contract_changes=[]。运行时校验后统一应用。",
            _ContractSubmission.model_json_schema(),
        ),
        ToolSpec(
            "update_state",
            "提交摘要和已压缩消息范围内的工作状态候选。必须调用一次；"
            "没有状态变更也要提交 state_changes={}。摘要 summary 必须非空。",
            _StateSubmission.model_json_schema(),
        ),
    ]


def parse_tool_candidates(calls: list[ToolCallDone]) -> SummaryCandidate:
    """两项各提交一次并全部校验后，才返回可应用的统一候选。"""
    if len(calls) != 2 or {call.name for call in calls} != {
        "update_contract", "update_state",
    }:
        raise ValueError("摘要必须且只能各调用一次合同和状态工具")
    if any(not call.id.strip() for call in calls) or len({
        call.id for call in calls
    }) != 2:
        raise ValueError("摘要工具调用 ID 必须非空且不能重复")
    inputs = {call.name: call.input for call in calls}
    contract = _ContractSubmission.model_validate(inputs["update_contract"])
    state = _StateSubmission.model_validate(inputs["update_state"])
    return parse_summary_output(json.dumps({
        **contract.model_dump(mode="json", exclude_unset=True),
        **state.model_dump(mode="json", exclude_unset=True),
    }, ensure_ascii=False))
