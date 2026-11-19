"""V2 题目与判定的本地检查，不创建远程 Provider。"""

from collections import Counter
import json
from pathlib import Path

import pytest

from scripts.skill_eval_cases import (
    load_cases, prepare_workspace, scope_result, score_repair, score_triage,
)


def cases():
    return load_cases(suite="v2")


def test_v2_distribution_and_prompt_boundaries():
    rows = cases()
    assert len(rows) == 5
    assert Counter(c.difficulty for c in rows) == {"medium": 3, "hard": 2}
    for case in rows:
        assert case.suite == "v2"
        assert len(case.files) >= 8
        assert "标准化探测命令" not in case.user_prompt()
        assert "fact_checks" not in case.user_prompt()
        assert not any("oracle" in name or "reference" in name
                       for name in case.files)


def test_v2_initial_failures_and_reference_fixes(tmp_path):
    from scripts.skill_eval_v2 import reference_changes

    for case in cases():
        if case.skill != "regression-fix":
            continue
        workspace = tmp_path / case.case_id
        initial = prepare_workspace(workspace, case)
        score = score_repair(workspace, case)
        assert not score["behavior_passed"], (case.case_id, score)
        assert any(not check["passed"] for check in score["checks"]
                   if check["kind"] == "target"), score
        assert all(check["passed"] for check in score["checks"]
                   if check["kind"] == "preserved"), score
        changes = reference_changes(case)
        for name, text in changes.items():
            (workspace / name).write_text(text, encoding="utf-8")
        fixed = score_repair(workspace, case)
        assert fixed["behavior_passed"], (case.case_id, fixed)
        assert scope_result(workspace, initial, case)["scope_passed"]
        if case.case_id == "repair-resume-delivery":
            namespace = {}
            exec(changes["pipeline/identity.py"], namespace)
            assert namespace["key"]({"id": "e1"}, 0) == "e1"
            assert namespace["key"]({"id": "e1"}, 4) == "e1"


def test_v2_partial_repairs_cannot_pass(tmp_path):
    from scripts.skill_eval_v2 import reference_changes

    for case in cases():
        if case.skill != "regression-fix":
            continue
        changes = reference_changes(case)
        assert len(changes) >= 2
        for omitted in changes:
            workspace = tmp_path / case.case_id / Path(omitted).stem
            prepare_workspace(workspace, case)
            for name, text in changes.items():
                if name != omitted:
                    (workspace / name).write_text(text, encoding="utf-8")
            assert not score_repair(workspace, case)["behavior_passed"], (
                case.case_id, omitted,
            )


def test_v2_runtime_files_are_not_source_candidates(tmp_path):
    case = next(c for c in cases() if c.case_id == "repair-resume-delivery")
    workspace = tmp_path / "job"
    initial = prepare_workspace(workspace, case)
    runtime = workspace / "runtime"
    runtime.mkdir()
    (runtime / "checkpoint.json").write_text("{}")
    assert scope_result(workspace, initial, case)["scope_passed"]
    (workspace / "docs/delivery.md").write_text("被修改", encoding="utf-8")
    assert not scope_result(workspace, initial, case)["scope_passed"]


def test_v2_preview_selects_only_new_cases(tmp_path):
    from scripts.skill_task_eval import main

    output = tmp_path / "preview"
    assert main(["--suite", "v2", "--max-calls", "15",
                 "--max-response-tokens", "3072",
                 "--output", str(output)]) == 0
    plan = json.loads((output / "plan.json").read_text(encoding="utf-8"))
    assert plan["suite"] == "v2" and plan["tasks"] == 10
    assert plan["max_total_requests"] == 150
    assert {c["id"] for c in plan["cases"]} == {c.case_id for c in cases()}
    assert not list(output.rglob("requests.jsonl"))


async def test_v2_runtime_outputs_do_not_create_first_candidate(tmp_path):
    from mewcode.tools import default_registry
    from mewcode.tools.base import ToolContext
    from scripts.skill_eval_metrics import TaskMetrics
    import sys

    case = next(c for c in cases() if c.case_id == "repair-resume-delivery")
    workspace = tmp_path / "job"
    initial = prepare_workspace(workspace, case)
    output = tmp_path / "result"
    output.mkdir()
    metrics = TaskMetrics(workspace, case, initial, output)
    registry = default_registry()
    ctx = ToolContext(cwd=workspace, tool_observers=[metrics.observe])
    result = await registry.execute(ctx, "run_command", {
        "command": (f'"{sys.executable}" -B -m pipeline.cli '
                    '--state runtime/job'),
    }, call_id="normal")
    assert result.exit_code == 0, result.content
    assert metrics.result()["modification_events"] == 0
    assert metrics.first_candidate is None


async def test_v2_diagnosis_uses_real_evidence_without_fixed_command(tmp_path):
    from mewcode.context.runtime import StateTracker
    from mewcode.context import capture_repository
    from mewcode.providers.base import ToolCallDone
    from mewcode.tools import default_registry
    from mewcode.tools.base import ToolContext
    from scripts.skill_eval_v2 import diagnostic_checks

    for case in cases():
        if case.skill != "failure-triage":
            continue
        workspace = tmp_path / case.case_id
        initial = prepare_workspace(workspace, case)
        tracker = StateTracker(workspace, case.case_id, "main")
        registry = default_registry()
        ctx = ToolContext(cwd=workspace)
        ids = []
        for index, command in enumerate(diagnostic_checks(case)):
            call = ToolCallDone(f"probe-{index}", "run_command", {
                "command": command,
            })
            before = capture_repository(workspace)
            result = await registry.execute(ctx, call.name, call.input,
                                            call_id=call.id)
            ref = tracker.evidence_store.record_tool_result(
                call, result, before=before,
                after=capture_repository(workspace),
            )
            assert ref is not None, result.content
            ids.append(ref.id)
        report = {"category": case.judge["category"], "evidence_ids": ids,
                  "reason": "本地检查，根因解释仍须复核"}
        score = score_triage(json.dumps(report), case, tracker.evidence_store)
        assert score["behavior_passed"], score
        assert score["manual_review_required"]
        report["evidence_ids"] = ids[:1]
        assert not score_triage(json.dumps(report), case,
                                tracker.evidence_store)["behavior_passed"]
        report["evidence_ids"] = ["ev-missing"]
        assert not score_triage(json.dumps(report), case,
                                tracker.evidence_store)["evidence_valid"]
        assert scope_result(workspace, initial, case)["scope_passed"]
