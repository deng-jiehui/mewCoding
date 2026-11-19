"""T4.4 未见题与版本切换本地检查；不发真实请求。"""

import json
import sys

import pytest

from scripts.skill_eval_cases import (
    load_cases, prepare_workspace, scope_result, score_repair,
)


def test_transfer_repair_requires_both_fixes(tmp_path):
    from scripts.skill_iteration_cases import reference_changes

    case = load_cases(suite="iteration")[0]
    workspace = tmp_path / "csv"
    initial = prepare_workspace(workspace, case)
    before = score_repair(workspace, case)
    assert not before["behavior_passed"]
    assert all(c["passed"] for c in before["checks"]
               if c["kind"] == "preserved")
    changes = reference_changes(case)
    for omitted in changes:
        for name in changes:
            (workspace / name).write_text(
                case.files[name] if name == omitted else changes[name],
                encoding="utf-8",
            )
        assert not score_repair(workspace, case)["behavior_passed"]
    for name, text in changes.items():
        (workspace / name).write_text(text, encoding="utf-8")
    assert score_repair(workspace, case)["behavior_passed"]
    assert scope_result(workspace, initial, case)["scope_passed"]


def test_transfer_diagnosis_and_sticky_counterexample(tmp_path):
    from scripts.skill_iteration_cases import local_diagnostic_rows

    case = load_cases(suite="iteration")[1]
    workspace = tmp_path / "rounding"
    initial = prepare_workspace(workspace, case)
    rows = local_diagnostic_rows(workspace)
    assert rows["default"][0]["result"] == "2"
    assert [r["result"] for r in rows["up_default"]] == ["3", "3"]
    assert [r["result"] for r in rows["default_up"]] == ["2", "3"]
    assert [r["result"] for r in rows["default_repeat"]] == ["2", "2"]
    assert [r["result"] for r in rows["up_even"]] == ["3", "2"]
    assert [r["result"] for r in rows["sticky"]] == ["3", "3"]
    assert scope_result(workspace, initial, case)["scope_passed"]
    assert "标准化探测命令" not in case.user_prompt()
    assert "HALF_EVEN" not in case.prompt


def test_iteration_preview_freezes_three_groups_without_provider(tmp_path):
    from scripts.skill_iteration_eval import main

    output = tmp_path / "preview"
    assert main(["--output", str(output)]) == 0
    plan = json.loads((output / "plan.json").read_text(encoding="utf-8"))
    assert plan["tasks"] == 6
    assert plan["max_total_requests"] == 90
    assert plan["groups"] == ["baseline", "old_skill", "candidate"]
    assert plan["cost"] is None
    assert not list(output.rglob("requests.jsonl"))
    assert len(plan["skill_versions"]) == 2


def test_iteration_preview_limits_authorized_two_groups(tmp_path):
    from scripts.skill_iteration_eval import main

    output = tmp_path / "two-groups"
    assert main([
        "--groups", "baseline", "candidate", "--output", str(output),
    ]) == 0
    plan = json.loads((output / "plan.json").read_text(encoding="utf-8"))
    assert plan["groups"] == ["baseline", "candidate"]
    assert plan["tasks"] == 4 and plan["max_total_requests"] == 60
    assert plan["group_order"] == [
        ["baseline", "candidate"], ["candidate", "baseline"],
    ]
    assert list(plan["skill_versions"]) == ["candidate"]
    assert not (output / "skills/old_skill").exists()
    assert not list(output.rglob("requests.jsonl"))


def test_candidate_is_separate_from_builtin_and_not_adopted(tmp_path):
    from scripts.skill_iteration_eval import (
        BASELINE, CANDIDATE, ROOT, freeze, versions,
    )

    _, _, plan = freeze(tmp_path / "preview", 15, "local",
                         groups=("baseline", "candidate"))
    assert CANDIDATE.resolve() != (ROOT / "src/mewcode/skills/builtin").resolve()
    assert plan["candidate_adoption"] == "not_adopted"
    assert versions(ROOT / "src/mewcode/skills/builtin") == versions(
        BASELINE / "baseline-skills",
    )
    assert plan["skill_versions"]["candidate"] == versions(CANDIDATE)


async def test_transfer_diagnosis_requires_complete_real_evidence(tmp_path):
    from mewcode.context import capture_repository
    from mewcode.context.runtime import StateTracker
    from mewcode.providers.base import ToolCallDone
    from mewcode.tools import default_registry
    from mewcode.tools.base import ToolContext
    from scripts.skill_eval_cases import score_triage
    from scripts.skill_iteration_cases import diagnostic_sequences

    case = load_cases(suite="iteration")[1]
    workspace = tmp_path / "rounding"
    prepare_workspace(workspace, case)
    tracker = StateTracker(workspace, "transfer", "main")
    registry = default_registry()
    ctx = ToolContext(cwd=workspace)
    ids = []
    for index, (name, requests) in enumerate(diagnostic_sequences().items()):
        module = "sticky" if name == "sticky" else "service"
        code = (f"import json; from billing.{module} import handle; "
                f"[print(json.dumps(handle(r))) for r in {requests!r}]")
        call = ToolCallDone(f"probe-{index}", "run_command", {
            "command": f'"{sys.executable}" -B -X utf8 -c "{code}"',
        })
        before = capture_repository(workspace)
        tool_result = await registry.execute(ctx, call.name, call.input,
                                             call_id=call.id)
        assert tool_result.exit_code == 0, tool_result.content
        ref = tracker.evidence_store.record_tool_result(
            call, tool_result, before=before,
            after=capture_repository(workspace),
        )
        ids.append(ref.id)
    report = {"category": "product", "evidence_ids": ids, "reason": "本地检查"}
    score = score_triage(json.dumps(report), case, tracker.evidence_store)
    assert score["behavior_passed"] and score["manual_review_required"]
    for omitted in (1, 2, 3, 4, 5):
        report["evidence_ids"] = ids[:omitted] + ids[omitted + 1:]
        assert not score_triage(
            json.dumps(report), case, tracker.evidence_store,
        )["behavior_passed"]
    report["evidence_ids"] = ["not-a-real-id"]
    score = score_triage(json.dumps(report), case, tracker.evidence_store)
    assert score["category_correct"] and not score["evidence_valid"]


@pytest.mark.parametrize("group", ["baseline", "old_skill", "candidate"])
async def test_iteration_group_loads_exact_frozen_version(tmp_path, group):
    from mewcode.config import Config
    from mewcode.providers.base import Done, Provider, TextDelta
    from scripts.eval_skills import run_one
    from scripts.skill_iteration_eval import freeze

    cases, roots, plan = freeze(tmp_path / "frozen", 2, "local")

    class Local(Provider):
        execution_kind = "local-scripted"

        async def stream(self, messages, *, system=None, tools=None):
            yield TextDelta("本地接线检查，不代表完成任务")
            yield Done("stop", None)

    config = Config(protocol="openai", model="local", api_key="unused",
                    base_url="unused", max_iterations=2)
    result = await run_one(
        tmp_path / "run", cases[0], group, 1, lambda *args: Local(),
        config=config, max_calls=2, rates=None, skill_root=roots.get(group),
    )
    assert result["error"] is None, result
    assert not result["warnings"]
    assert not result["accepted"]
    assert result["skill_loaded"] == (group != "baseline")
    if group != "baseline":
        assert result["skill_version"]["content_hash"] == (
            plan["skill_versions"][group]["regression-fix"]["content_hash"]
        )
