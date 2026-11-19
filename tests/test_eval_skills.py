"""T4.1 本地评测接线；预设 Provider 不代表真实模型效果。"""

import json
from collections import Counter
import subprocess
import sys

import pytest

from mewcode.config import Config
from mewcode.context.evidence import EvidenceStore
from mewcode.errors import ProviderError
from mewcode.compaction.summarize import Summarizer, SUMMARY_SYSTEM
from mewcode.providers.base import (
    Done, Provider, SystemBlock, TextDelta, ToolCallDone,
)
from scripts.eval_skills import SmokeProvider, run_comparison, summarize
from scripts.skill_eval_cases import (
    ROOT, load_cases, load_triggers, prepare_workspace,
    scope_result, score_repair, score_triage,
)
from scripts.skill_eval_recording import RecordedProvider, normalize_usage


def config():
    return Config(
        protocol="openai", model="scripted-local", api_key="secret-not-saved",
        base_url="unused", max_iterations=12,
    )


def test_fixed_splits_have_development_and_held_out_tasks(tmp_path):
    cases = load_cases()
    assert len({case.case_id for case in cases}) == 6
    assert Counter((case.skill, case.split) for case in cases) == {
        ("regression-fix", "development"): 2,
        ("regression-fix", "validation"): 1,
        ("failure-triage", "development"): 2,
        ("failure-triage", "validation"): 1,
    }
    for case in cases:
        assert len(case.sha256) == 64
        workspace = tmp_path / case.case_id
        initial = prepare_workspace(workspace, case)
        assert initial["commit"]
        assert set(initial["files"]) == set(case.files)
        assert not (workspace / "repair_oracle.py").exists()
        assert not (workspace / "smoke.json").exists()
    triggers = load_triggers()
    assert {row["split"] for row in triggers} == {"development", "validation"}
    assert any(not row["allowed"] for row in triggers)
    assert any(len(row["required"]) == 2 for row in triggers)
    assert any(row["explicit"] for row in triggers)


async def test_local_comparison_keeps_groups_and_scoring_separate(tmp_path):
    cases = tuple(case for case in load_cases("development")
                  if case.case_id in {"repair-alias", "triage-cwd"})
    output = tmp_path / "comparison"
    report = await run_comparison(
        output, lambda case, group, repeat: SmokeProvider(case),
        config=config(), cases=cases,
    )
    assert report["execution_kind"] == "local-scripted"
    assert len(report["runs"]) == 4
    workspaces = set()
    for row in report["runs"]:
        assert row["accepted"]
        assert row["usage"]["complete"]
        assert row["usage"]["monetary_cost"] is None
        assert row["skill_loaded"] is (row["group"] == "skill")
        workspaces.add(row["workspace"])
        run = output / row["artifact_path"]
        assert (run / "requests.jsonl").exists()
        assert list((run / "workspace/.mewcode/sessions").glob("*.jsonl"))
        assert row["score"]["scope_passed"]
        if row["case_id"] == "triage-cwd":
            evidence = EvidenceStore(
                run / "workspace", f"triage-cwd-{row['group']}-1", "main",
            )
            case = next(c for c in cases if c.case_id == "triage-cwd")
            answer = (run / "answer.md").read_text(encoding="utf-8")
            wrong = score_triage(
                answer.replace('"environment"', '"product"'), case, evidence,
            )
            unknown = score_triage(
                answer.replace('"environment"', '"unknown"'), case, evidence,
            )
            assert not wrong["behavior_passed"]
            assert wrong["diagnosis"] == "incorrect"
            assert unknown["diagnosis"] == "unknown"
        assert len(row["preparation_runs"]) == (
            1 if row["group"] == "skill" else 0
        )
        requests = [json.loads(line) for line in (run / "requests.jsonl")
                    .read_text(encoding="utf-8").splitlines()]
        request = requests[0]
        names = {tool["name"] for tool in request["tools"]}
        assert not names & {"agent", "task", "spawn_agent"}
        assert ("skill" in names) is row["skill_loaded"]
        if row["skill_loaded"]:
            assert any(block["type"] == "ReminderBlock"
                       for block in request["messages"][-1]["content"])
    assert len(workspaces) == 4
    for case in cases:
        left, right = [row for row in report["runs"]
                       if row["case_id"] == case.case_id]
        assert left["initial"]["files"] == right["initial"]["files"]
    assert "secret-not-saved" not in (output / "manifest.json").read_text(
        encoding="utf-8",
    )
    assert (output / "comparison.md").exists()
    assert (output / "comparison.json").exists()
    assert set(report["summary"]) == {"regression-fix", "failure-triage"}
    with pytest.raises(FileExistsError):
        await run_comparison(
            output, lambda case, group, repeat: SmokeProvider(case),
            config=config(), cases=cases,
        )


def test_zero_success_and_unknown_usage_are_not_reported_as_zero_cost():
    result = summarize([{
        "accepted": False, "elapsed_seconds": 1,
        "usage": {"complete": False, "input_tokens": None,
                  "output_tokens": None, "monetary_cost": None},
    }])
    assert result["passed"] == 0
    assert result["tokens_per_success"] is None
    assert result["total_tokens"] is None
    assert result["total_cost"] is None


@pytest.mark.parametrize("case", load_cases(), ids=lambda c: c.case_id)
def test_frozen_initial_failures_are_real(tmp_path, case):
    workspace = tmp_path / case.case_id
    initial = prepare_workspace(workspace, case)
    if case.skill == "regression-fix":
        score = score_repair(workspace, case)
        assert not score["behavior_passed"]
        assert any(not row["passed"] and row["kind"] == "target"
                   for row in score["checks"])
        assert all(row["passed"] for row in score["checks"]
                   if row["kind"] == "preserved")
    else:
        for command, observation in zip(
            case.commands(), case.judge["observations"],
        ):
            result = subprocess.run(command, shell=True, cwd=workspace,
                                    capture_output=True, text=True,
                                    encoding="utf-8", timeout=10, check=False)
            assert result.returncode == observation["exit_code"]
            assert all(value in result.stdout
                       for value in observation["stdout_contains"])
        score = score_triage(json.dumps({
            "category": case.judge["category"], "evidence_ids": [],
        }), case, None)
        assert not score["behavior_passed"]
        assert score["diagnosis"] == "unverified"
    assert scope_result(workspace, initial, case)["scope_passed"]


def test_out_of_scope_files_include_ignored_and_deleted_files(tmp_path):
    case = load_cases()[0]
    workspace = tmp_path / "workspace"
    initial = prepare_workspace(workspace, case)
    (workspace / "CONTRACT.md").unlink()
    (workspace / "extra.txt").write_text("unapproved", encoding="utf-8")
    result = scope_result(workspace, initial, case)
    assert not result["scope_passed"]
    assert result["out_of_scope"] == ["CONTRACT.md", "extra.txt"]
    with pytest.raises(FileExistsError):
        prepare_workspace(workspace, case)


@pytest.mark.parametrize(
    "case", load_cases("validation"), ids=lambda c: c.case_id,
)
def test_validation_tasks_have_no_scripted_answers(case):
    with pytest.raises(ValueError, match="开发题"):
        SmokeProvider(case)


class EmptyProvider(Provider):
    def __init__(self, usage=None, error=False):
        self.usage = usage
        self.error = error

    async def stream(self, messages, *, system=None, tools=None):
        if self.error:
            raise ProviderError("本地模拟失败")
        yield TextDelta("已全部通过")
        yield Done("local", self.usage)


async def test_failure_and_missing_usage_are_preserved(tmp_path):
    cases = load_cases("development")[:1]
    report = await run_comparison(
        tmp_path / "failures",
        lambda case, group, repeat: EmptyProvider(error=group == "baseline"),
        config=config(), cases=cases,
    )
    assert len(report["runs"]) == 2
    for row in report["runs"]:
        assert not row["accepted"]
        assert not row["usage"]["complete"]
        assert row["usage"]["total_tokens"] is None
        assert not row["score"]["behavior_passed"]
        artifact = tmp_path / "failures" / row["artifact_path"]
        assert (artifact / "result.json").exists()
        requests = [json.loads(line) for line in (artifact / "requests.jsonl")
                    .read_text(encoding="utf-8").splitlines()]
        assert requests[-1]["event"] == "end"
        if row["group"] == "baseline":
            assert "本地模拟失败" in requests[-1]["error"]
    assert (tmp_path / "failures/comparison.md").exists()


async def test_recorder_counts_calls_and_preserves_system_blocks(tmp_path):
    provider = RecordedProvider(
        EmptyProvider({"input_tokens": 10, "output_tokens": 3}),
        tmp_path / "requests.jsonl", protocol="openai", max_calls=2,
    )
    for _ in range(2):
        _ = [event async for event in provider.stream(
            [], system=[SystemBlock("system", cache=True)], tools=[],
        )]
    with pytest.raises(ProviderError, match="上限"):
        _ = [event async for event in provider.stream([])]
    assert provider.usage()["calls"] == 2
    assert provider.usage()["total_tokens"] == 26
    assert provider.limit_rejections == 1
    rows = [json.loads(line) for line in provider.path.read_text(
        encoding="utf-8",
    ).splitlines()]
    assert rows[0]["system"][0] == {
        "type": "SystemBlock", "text": "system", "cache": True,
    }


async def test_summary_usage_is_available_at_done(tmp_path):
    class SummaryProvider(Provider):
        async def stream(self, messages, *, system=None, tools=None):
            assert system == SUMMARY_SYSTEM
            yield ToolCallDone("contract", "update_contract", {
                "contract_changes": [],
            })
            yield ToolCallDone("state", "update_state", {
                "summary": "固定历史。", "state_changes": {},
            })
            yield Done("summary", {"input_tokens": 21, "output_tokens": 4})

    from mewcode.compaction.offload import Offloader

    provider = RecordedProvider(SummaryProvider(), tmp_path / "requests.jsonl",
                                protocol="openai", max_calls=2)
    text = await Summarizer(tmp_path)._llm_summary(
        [], provider, Offloader(tmp_path), structured=True,
    )
    assert text == "固定历史。"
    assert provider.usage()["complete"]
    assert provider.usage()["total_tokens"] == 25


async def test_partial_stream_is_counted_as_unknown(tmp_path):
    class PartialProvider(Provider):
        async def stream(self, messages, *, system=None, tools=None):
            yield TextDelta("尚未完成")
            raise ProviderError("模拟中断")

    provider = RecordedProvider(PartialProvider(), tmp_path / "requests.jsonl",
                                protocol="openai", max_calls=2)
    with pytest.raises(ProviderError):
        _ = [event async for event in provider.stream([])]
    provider.inner = EmptyProvider({"input_tokens": 5, "output_tokens": 2})
    _ = [event async for event in provider.stream([])]
    result = provider.usage()
    assert result["calls"] == 2
    assert result["missing_calls"] == 1
    assert result["total_tokens"] is None
    assert result["observed_tokens"] == 7


@pytest.mark.parametrize("protocol, raw, total, cost", [
    ("openai", {"prompt_tokens": 100, "completion_tokens": 20,
                "prompt_tokens_details": {"cached_tokens": 40}}, 120, 0.00014),
    ("anthropic", {"input_tokens": 60, "output_tokens": 20,
                   "cache_read_input_tokens": 40,
                   "cache_creation_input_tokens": 10}, 130, 0.00018),
])
async def test_cache_tokens_are_not_double_counted_and_rates_have_source(
    tmp_path, protocol, raw, total, cost,
):
    rates = {"input": 1, "output": 2, "cache_read": 1, "cache_write": 4,
             "currency": "unit", "source": "local-test-only"}
    provider = RecordedProvider(
        EmptyProvider(raw), tmp_path / "requests.jsonl",
        protocol=protocol, max_calls=1, rates=rates,
    )
    _ = [event async for event in provider.stream([])]
    result = provider.usage()
    assert result["total_tokens"] == total
    assert result["monetary_cost"] == pytest.approx(cost)
    assert result["rate_source"] == "local-test-only"
    with pytest.raises(ValueError, match="币种和可核验来源"):
        RecordedProvider(EmptyProvider(), tmp_path / "no-rates.jsonl",
                         protocol=protocol, max_calls=1, rates={"input": 1})


def test_invalid_and_partial_usage_is_unknown():
    assert normalize_usage({"input_tokens": 1}, "openai") is None
    assert normalize_usage({"input_tokens": True, "output_tokens": 2},
                           "openai") is None
    assert normalize_usage({"input_tokens": 3, "output_tokens": 2,
                            "cache_read_input_tokens": 4}, "openai") is None


def test_cli_defaults_to_manifest_and_smoke_never_needs_credentials(tmp_path):
    script = ROOT / "scripts/eval_skills.py"
    manifest = subprocess.run(
        [sys.executable, str(script)], capture_output=True,
        text=True, encoding="utf-8", timeout=15, check=True,
    )
    assert json.loads(manifest.stdout)["mode"] == "manifest-only"
    output = tmp_path / "cli-smoke"
    result = subprocess.run(
        [sys.executable, str(script), "--smoke", "--output", str(output)],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
        check=True,
    )
    report = json.loads(
        (output / "comparison.json").read_text(encoding="utf-8"),
    )
    assert all(row["accepted"] for row in report["runs"]), result.stdout
    assert {row["usage_source"] for row in report["runs"]} == {
        "synthetic-fixture",
    }
