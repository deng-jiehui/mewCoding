"""T3 摘要候选与压缩快照渲染。"""

import json
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

from mewcode import context as api
from mewcode.context.policy import ContextPolicy, parse_summary_output


def test_parse_summary_candidate_supports_add_replace_and_empty_state():
    raw = json.dumps({
        "summary": "用户补充了回归测试要求。",
        "contract_changes": [{
            "source_id": "msg-1",
            "changes": [{
                "operation": "add", "kind": "acceptance",
                "text": "补充回归测试。", "source_quote": "补充回归测试。",
            }],
        }],
        "state_changes": {},
    }, ensure_ascii=False)

    candidate = parse_summary_output(raw)

    assert candidate.summary == "用户补充了回归测试要求。"
    assert candidate.contract_changes["msg-1"][0].operation == "add"
    assert candidate.state_changes is None


def test_render_snapshot_escapes_text_and_limits_evidence_index():
    contract = api.create_contract("task")
    state = api.create_state("task", "main")
    now = datetime.now(timezone.utc)
    snap = api.RepoSnapshot(root=str("."), captured_at=now)
    refs = tuple(api.EvidenceRef(
        id=f"ev-{i:032x}", task_id="task", agent_id="main",
        call_id=f"call-{i}", tool_name="read_file", kind="file",
        outcome="succeeded", content_hash="a" * 64,
        before=snap, after=snap, created_at=now,
    ) for i in range(3))
    state = api.WorkingState.model_validate({
        **state.model_dump(),
        "phase": "验证 <阶段>",
        "evidence": refs,
    })
    policy = ContextPolicy(max_evidence=2)

    xml_text = policy.render_snapshot(
        contract, state,
        boundary={
            "through_message": "msg-42",
            "coverage": "complete",
        },
    )
    root = ET.fromstring(xml_text)

    assert root.attrib["through-message"] == "msg-42"
    assert root.findtext("working-state/phase") == "验证 <阶段>"
    assert root.find("evidence-index/omitted") is not None
