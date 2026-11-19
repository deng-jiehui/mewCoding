"""T3 摘要候选解析和已压缩范围快照渲染。"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Any

from mewcode.context.model import RequirementChange, TaskContract
from mewcode.context.state import StateChanges, WorkingState

_JSON_FENCE = re.compile(r"```json\s*\n(.*?)\n```", re.S | re.I)
_JSON_TAG = re.compile(r"<summary-json>\s*(.*?)\s*</summary-json>", re.S)


@dataclass(frozen=True)
class SummaryCandidate:
    """一次摘要调用产出的摘要和结构化候选。"""

    summary: str
    contract_changes: dict[str, tuple[RequirementChange, ...]]
    state_changes: StateChanges | None


def _payload_text(raw: str) -> str:
    text = raw.strip()
    if text.startswith("{"):
        return text
    match = _JSON_FENCE.search(text) or _JSON_TAG.search(text)
    if match is None:
        raise ValueError("摘要响应缺少 JSON 结构化载荷")
    return match.group(1).strip()


def parse_summary_output(raw: str) -> SummaryCandidate:
    """解析严格的摘要 JSON；不接受模型自行填写来源身份。"""
    try:
        payload: Any = json.loads(_payload_text(raw))
    except (json.JSONDecodeError, TypeError) as exc:
        raise ValueError("摘要 JSON 无法解析") from exc
    if not isinstance(payload, dict):
        raise ValueError("摘要载荷必须是 JSON 对象")
    summary = payload.get("summary")
    groups = payload.get("contract_changes", [])
    state_payload = payload.get("state_changes", {})
    if not isinstance(summary, str) or not summary.strip():
        raise ValueError("摘要必须包含非空 summary")
    if not isinstance(groups, list) or not isinstance(state_payload, dict):
        raise ValueError("摘要候选字段类型错误")

    changes: dict[str, tuple[RequirementChange, ...]] = {}
    for group in groups:
        if not isinstance(group, dict):
            raise ValueError("合同候选分组必须是对象")
        source_id = group.get("source_id")
        raw_changes = group.get("changes")
        if not isinstance(source_id, str) or not source_id.strip():
            raise ValueError("合同候选缺少 source_id")
        if not isinstance(raw_changes, list):
            raise ValueError("合同候选 changes 必须是数组")
        if source_id in changes:
            raise ValueError("同一 source_id 不能重复分组")
        changes[source_id] = tuple(
            RequirementChange.model_validate(item) for item in raw_changes
        )

    state = StateChanges.model_validate(state_payload) if state_payload else None
    return SummaryCandidate(summary.strip(), changes, state)


class ContextPolicy:
    """把已压缩范围的合同、状态和证据索引渲染成 XML。"""

    def __init__(self, *, max_evidence: int = 8) -> None:
        if max_evidence < 1:
            raise ValueError("max_evidence 必须为正数")
        self.max_evidence = max_evidence

    def render_snapshot(
        self, contract: TaskContract, state: WorkingState, *, boundary: dict,
    ) -> str:
        if contract.task_id != state.task_id:
            raise ValueError("合同和工作状态不属于同一任务")
        root = ET.Element("context-snapshot", {
            "captured-at": "compaction",
            "through-message": str(boundary.get("through_message", "unknown")),
            "contract-revision": str(contract.revision),
            "state-revision": str(state.revision),
            "coverage": str(boundary.get("coverage", "complete")),
        })
        interpretation = ET.SubElement(root, "interpretation")
        interpretation.text = (
            "仅描述截至上述消息边界的已压缩内容；"
            "后续用户要求和工具观察优先。"
        )
        contract_node = ET.SubElement(root, "contract")
        for req in contract.requirements:
            if req.status != "active":
                continue
            node = ET.SubElement(contract_node, "requirement", {
                "id": req.id, "kind": req.kind, "status": req.status,
                "source-id": req.source.source_id,
            })
            node.text = req.text

        state_node = ET.SubElement(root, "working-state")
        for name in ("phase", "next_action", "blocked_reason"):
            value = getattr(state, name)
            if value:
                ET.SubElement(state_node, name.replace("_", "-")).text = value
        items = ET.SubElement(state_node, "items")
        for item in state.items:
            node = ET.SubElement(items, "item", {
                "id": item.id, "status": item.status,
            })
            node.text = item.text

        evidence_node = ET.SubElement(root, "evidence-index", {
            "total": str(len(state.evidence)),
            "shown": str(min(len(state.evidence), self.max_evidence)),
        })
        for ref in state.evidence[: self.max_evidence]:
            ET.SubElement(evidence_node, "evidence", {
                "id": ref.id, "validity": "unknown", "outcome": ref.outcome,
                "tool": ref.tool_name,
            })
        omitted = len(state.evidence) - self.max_evidence
        if omitted > 0:
            ET.SubElement(evidence_node, "omitted", {
                "count": str(omitted),
            }).text = "其余证据已保存，当前快照未展开。"
        return ET.tostring(root, encoding="unicode")
