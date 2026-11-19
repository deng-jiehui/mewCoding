"""T4.2 首轮 Skill 选择与描述比较；本地响应不代表真实效果。"""

import json
import subprocess
import sys

import pytest

from mewcode.config import Config
from mewcode.providers.base import Done, Provider, TextDelta, ToolCallDone
from mewcode.skills.tool import SkillTool
from scripts.skill_trigger_eval import (
    load_variants, prepare_trigger_batch, score_trigger, select_candidate,
    summarize_triggers, run_trigger_comparison, TriggerSmokeProvider,
    BoundedTriggerOpenAI,
    stage_supplement,
)


def config():
    return Config(protocol="openai", model="scripted-trigger",
                  base_url="unused", api_key="not-in-manifest")


def case(**changes):
    return {
        "id": "repair", "split": "development", "prompt": "定位并修复缺陷",
        "required": ["regression-fix"], "allowed": ["regression-fix"],
        "forbidden": ["failure-triage"], "explicit": False, **changes,
    }


CATALOG = {"regression-fix", "failure-triage", "commit", "code-review", "test"}


def score(row, calls=(), complete=True):
    return score_trigger(row, calls, complete=complete, catalog=CATALOG)


def test_only_actual_activation_calls_count_as_selected_skills():
    # 忽略自报和 deactivate，不能因为参数里提到了名称就认定激活。
    assert not score(case())["passed"]
    result = score(case(), [ToolCallDone("a", "skill", {
        "name": "regression-fix", "operation": "deactivate",
    })])
    assert result["selected"] == []
    assert result["missed"] == ["regression-fix"]
    result = score(case(), [ToolCallDone("a", "skill", {
        "name": "regression-fix",
    })])
    assert result["passed"]


def test_combinations_and_near_negative_use_required_and_allowed_sets():
    combined = case(required=["regression-fix", "failure-triage"],
                    allowed=["regression-fix", "failure-triage"], forbidden=[])
    result = score(combined, [ToolCallDone("a", "skill", {
        "name": "regression-fix",
    })])
    assert result["missed"] == ["failure-triage"]
    assert not result["passed"]
    negative = case(required=[], allowed=[], forbidden=list(CATALOG))
    assert score(negative)["passed"]
    assert score(negative, [ToolCallDone("a", "skill", {
        "name": "commit",
    })])["unexpected"] == ["commit"]


def test_stage_supplement_preserves_original_combination_score():
    item = case(id="dev-combined", explicit=True,
                required=["regression-fix", "failure-triage"],
                allowed=["regression-fix", "failure-triage"], forbidden=[])
    calls = [ToolCallDone("a", "skill", {"name": "failure-triage"})]
    original = score(item, calls)
    rows = [{"case": item, "variant": "current", "score": original,
             "calls": [{"id": "a", "name": "skill",
                        "input": {"name": "failure-triage"}}],
             "usage": {"complete": False, "total_tokens": None,
                       "monetary_cost": None}}]
    supplementary = stage_supplement(rows)
    assert not original["passed"]
    assert supplementary["summary"]["development"]["current"]["passed"] == 1
    assert supplementary["used_for_selection"] is False


def test_unknown_incomplete_and_confused_calls_are_not_successes():
    wrong = score(case(), [ToolCallDone("a", "skill", {
        "name": "failure-triage",
    })])
    assert wrong["confused"]
    assert wrong["unexpected"] == ["failure-triage"]
    assert not wrong["passed"]
    invalid = score(case(), [ToolCallDone("a", "skill", {"name": "made-up"})])
    assert invalid["invalid_calls"]
    assert not invalid["passed"]
    partial = score(case(), [ToolCallDone("a", "skill", {
        "name": "regression-fix",
    })], complete=False)
    assert partial["passed"] is None
    assert partial["status"] == "unknown"
    unknown_tool = score(case(required=[], allowed=[]), [ToolCallDone(
        "bad", "made_up_tool", {},
    )])
    assert not unknown_tool["passed"]


def row(variant, item, passed):
    result = score(item, [ToolCallDone("a", "skill", {
        "name": "regression-fix" if passed else "failure-triage",
    })])
    return {"variant": variant, "case": item, "score": result,
            "usage": {"complete": False, "total_tokens": None,
                      "monetary_cost": None}}


def test_selection_ignores_validation_and_keeps_current_on_ties():
    rows = [row("current", case(), True),
            row("intent-boundaries", case(), True),
            row("current", case(id="validation", split="validation"), False),
            row("intent-boundaries", case(id="validation", split="validation"),
                True)]
    selection = select_candidate(rows)
    assert selection["selected"] == "current"
    assert selection["reason"] == "tie_keep_current"
    rows[0] = row("current", case(), False)
    assert select_candidate(rows)["selected"] == "intent-boundaries"
    summary = summarize_triggers(rows[:2])
    assert summary["total"] == 2
    assert summary["autonomous"]["passed"] == 1
    assert summary["per_skill"]["regression-fix"]["missed"] == 1
    assert summary["total_tokens"] is None


def test_explicit_only_improvement_cannot_choose_a_candidate():
    rows = [row("current", case(), True),
            row("intent-boundaries", case(), True)]
    explicit = case(id="explicit", explicit=True)
    rows += [row("current", explicit, False),
             row("intent-boundaries", explicit, True)]
    assert select_candidate(rows)["selected"] == "current"


async def test_truncation_and_provider_error_leave_unknown_results(tmp_path):
    class IncompleteProvider(Provider):
        async def stream(self, messages, *, system=None, tools=None):
            yield ToolCallDone("call", "skill", {"name": "regression-fix"})
            yield Done("length", {"input_tokens": 12, "output_tokens": 2})

    report = await run_trigger_comparison(
        tmp_path / "truncated", lambda item, variant: IncompleteProvider(),
        config=config(),
    )
    assert all(row["score"]["passed"] is None for row in report["runs"])
    assert report["selection"]["reason"] == "incomplete_keep_current"

    class BrokenProvider(Provider):
        async def stream(self, messages, *, system=None, tools=None):
            raise RuntimeError("固定本地异常")
            yield  # 保持异步生成器接口。

    failed = await run_trigger_comparison(
        tmp_path / "failed", lambda item, variant: BrokenProvider(),
        config=config(),
    )
    assert failed["total_tokens"] is None
    assert all(row["score"]["status"] == "unknown" for row in failed["runs"])
    assert all("固定本地异常" in row["error"] for row in failed["runs"])
    assert failed["requests"] == 3
    assert failed["stopped"]["reason"] == "consecutive_provider_errors"
    assert failed["validation_status"] == "not_run"


def test_prepared_batch_varies_only_descriptions(tmp_path):
    variants = load_variants()
    assert [v["id"] for v in variants] == ["current", "intent-boundaries"]
    output = tmp_path / "prepared"
    prepared = prepare_trigger_batch(output, config=config())
    assert prepared["max_requests"] == 22
    assert prepared["development_requests"] == 12
    assert set(prepared["catalog"]) == CATALOG
    assert prepared["execution_mode"] == "first-response-only"
    assert "not-in-manifest" not in (output / "manifest.json").read_text(
        encoding="utf-8",
    )
    requests = json.loads((output / "request-preview.json").read_text(
        encoding="utf-8",
    ))
    assert len(requests) == 12
    first, candidate = requests[0], requests[6]
    assert first["messages"] == candidate["messages"]
    assert first["tools"] == candidate["tools"]
    assert {tool["name"] for tool in first["tools"]} >= {
        "skill", "read_file", "run_command",
    }
    assert not any("SOP" in block["text"] for block in first["system"])
    with pytest.raises(FileExistsError):
        prepare_trigger_batch(output, config=config())


def test_real_request_limit_is_sent_by_evaluation_provider_only():
    cfg = config()
    cfg.max_tokens = 768
    provider = BoundedTriggerOpenAI(cfg)
    payload = provider._payload([], None, None)
    assert payload["max_tokens"] == 768
    assert payload["model"] == "scripted-trigger"


def test_cli_smoke_records_actual_calls_without_reading_credentials(tmp_path):
    output = tmp_path / "cli"
    result = subprocess.run(
        [sys.executable, "scripts/skill_trigger_eval.py", "--smoke",
         "--output", str(output)], capture_output=True,
        text=True, encoding="utf-8", timeout=30, check=True,
    )
    assert str(output) in result.stdout
    report = json.loads((output / "trigger-report.json").read_text(
        encoding="utf-8",
    ))
    assert report["requests"] == 17
    assert not report["published"]


async def test_comparison_freezes_development_selection_before_validation(
    tmp_path, monkeypatch,
):
    output = tmp_path / "comparison"

    async def no_execution(*args, **kwargs):
        raise AssertionError("首轮选择不能执行工具")

    monkeypatch.setattr(SkillTool, "run", no_execution)

    def factory(item, variant):
        if item["split"] == "validation":
            selection = json.loads((output / "selection.json").read_text(
                encoding="utf-8",
            ))
            assert selection["selected"] == "current"
        return TriggerSmokeProvider(item)

    report = await run_trigger_comparison(output, factory, config=config())
    assert report["selection"]["selected"] == "current"
    assert len(report["runs"]) == 17
    assert report["execution_kind"] == "local-scripted"
    assert report["recommendation"]["action"] == "keep_current"
    assert report["summary"]["development"]["current"]["total"] == 6
    assert report["summary"]["validation"]["current"]["total"] == 5
    assert all(row["usage"]["monetary_cost"] is None for row in report["runs"])
    assert (output / "trigger-report.md").exists()


async def test_candidate_is_selected_only_on_development_and_not_reselected(
    tmp_path,
):
    output = tmp_path / "candidate"

    class CandidateProvider(Provider):
        execution_kind = "local-scripted"

        def __init__(self, item, variant):
            self.item, self.variant = item, variant

        async def stream(self, messages, *, system=None, tools=None):
            # 开发中候选改善，验证中候选退化，验证只能拒绝它。
            wrong = ((self.variant == "current"
                      and self.item["id"] == "dev-near-negative")
                     or (self.variant != "current"
                         and self.item["split"] == "validation"))
            names = ["commit"] if wrong else self.item["required"]
            for i, name in enumerate(names):
                yield ToolCallDone(str(i), "skill", {"name": name})
            if not names:
                yield TextDelta("直接回答")
            yield Done("local", {"input_tokens": 10, "output_tokens": 3})

    def factory(item, variant):
        if item["split"] == "validation":
            assert json.loads((output / "selection.json").read_text(
                encoding="utf-8",
            ))["selected"] == "intent-boundaries"
        return CandidateProvider(item, variant)

    report = await run_trigger_comparison(output, factory, config=config())
    assert len(report["runs"]) == 22
    assert report["selection"]["selected"] == "intent-boundaries"
    assert report["recommendation"]["action"] == "keep_current"
    assert report["recommendation"]["reason"] == "validation_regressed"


async def test_text_claim_does_not_replace_a_tool_call_and_failure_is_unknown(
    tmp_path,
):
    class TextProvider(Provider):
        async def stream(self, messages, *, system=None, tools=None):
            yield TextDelta("我已经激活 regression-fix，所有检查都通过了")
            yield Done("end", None)

    report = await run_trigger_comparison(
        tmp_path / "text", lambda item, variant: TextProvider(),
        config=config(),
    )
    positive = next(row for row in report["runs"]
                    if row["case"]["id"] == "dev-repair")
    assert positive["score"]["selected"] == []
    assert not positive["score"]["passed"]
    assert positive["usage"]["total_tokens"] is None
