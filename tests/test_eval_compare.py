"""T6 对照调度和统计测试；不调用真实模型。"""

import json
import subprocess
import sys

import pytest

from mewcode.compaction.summarize import LEGACY_SUMMARY_SYSTEM, SUMMARY_SYSTEM
from mewcode.providers.base import Done, Provider, TextDelta, ToolCallDone
from scripts.eval_compare import run_comparison, summarize_variant
from scripts.eval_scope_example import SCOPE, SCOPE_CASE


class ComparisonProvider(Provider):
    """把两种摘要变体收敛到同一条确定的修复轨迹。"""

    def __init__(self, mode):
        self.mode = mode
        self.step = 0

    async def stream(self, messages, *, system=None, tools=None):
        if system in {SUMMARY_SYSTEM, LEGACY_SUMMARY_SYSTEM}:
            if self.mode == "structured":
                yield ToolCallDone("contract", "update_contract", {
                    "contract_changes": [{
                        "source_id": "msg-0", "changes": [{
                            "operation": "add", "kind": "scope",
                            "text": SCOPE, "source_quote": SCOPE,
                        }],
                    }],
                })
                yield ToolCallDone("state", "update_state", {
                    "summary": "保留任务范围。", "state_changes": {},
                })
            else:
                yield TextDelta(
                    '{"summary":"保留任务范围。",'
                    '"contract_changes":[],"state_changes":{}}'
                )
            yield Done("end_turn", None)
            return
        if self.step == 0:
            yield ToolCallDone("read", "read_file", {"path": "shipping.py"})
            self.step += 1
        elif self.step == 1:
            yield ToolCallDone("edit", "edit_file", {
                "path": "shipping.py", "old_string": " > ",
                "new_string": " >= ",
            })
            self.step += 1
        else:
            yield TextDelta("已经完成。")
        yield Done("end_turn", None)


@pytest.mark.asyncio
async def test_comparison_pairs_variants_and_keeps_snapshot_metric(tmp_path):
    order = []

    def factory(_case, mode, _repeat):
        order.append(mode)
        return ComparisonProvider(mode)

    report = await run_comparison(
        tmp_path / "comparison", factory, model="scripted-test",
        protocol="openai", cases=(SCOPE_CASE,), repeats=2,
        model_settings={"max_tokens": 4096, "api_key": "private-secret"},
    )

    assert report["status"] == "completed"
    assert len(report["runs"]) == 4
    assert order == ["legacy", "structured", "structured", "legacy"]
    assert report["source"]["commit"]
    assert report["source"]["code_sha256"]
    assert report["settings"] == {"max_tokens": 4096}
    assert "private-secret" not in (
        tmp_path / "comparison" / "manifest.json"
    ).read_text(encoding="utf-8")
    assert report["case_manifest"][0]["sha256"]
    assert report["by_split"]["development"]["legacy"]["runs"] == 2
    assert all(row["acceptance_passed"] for row in report["runs"])
    assert report["summary"]["legacy"]["acceptance_pass_rate_percent"] == 100.0
    assert report["summary"]["structured"]["acceptance_pass_rate_percent"] == 100.0
    assert report["summary"]["legacy"]["structured_snapshot_rate_percent"] == 0.0
    assert report["summary"]["structured"]["structured_snapshot_rate_percent"] == 100.0
    assert report["deltas_structured_minus_legacy"][
        "acceptance_pass_rate_percent"
    ] == 0.0
    assert (tmp_path / "comparison" / "comparison.json").is_file()
    assert (tmp_path / "comparison" / "comparison.md").is_file()
    assert (
        tmp_path / "comparison" / "runs" / SCOPE_CASE.case_id
        / "legacy" / "repeat-01" / "report.json"
    ).is_file()


@pytest.mark.asyncio
async def test_comparison_records_provider_setup_failure(tmp_path):
    def factory(_case, _mode, _repeat):
        raise RuntimeError("模拟 provider 初始化失败")

    report = await run_comparison(
        tmp_path / "comparison", factory, model="scripted-test",
        protocol="openai", cases=(SCOPE_CASE,), repeats=1,
    )

    assert len(report["runs"]) == 2
    assert report["summary"]["legacy"]["acceptance_pass_rate_percent"] == 0.0
    error_path = (
        tmp_path / "comparison" / "runs" / SCOPE_CASE.case_id
        / "legacy" / "repeat-01" / "report.json"
    )
    assert "模拟 provider 初始化失败" in error_path.read_text(encoding="utf-8")
    assert report["summary"]["legacy"]["constraint_violation_rate_percent"] is None
    assert report["summary"]["legacy"]["scope_unknown_runs"] == 1


@pytest.mark.asyncio
async def test_close_failure_is_saved_in_trial_and_aggregate(tmp_path):
    class BrokenClient:
        async def aclose(self):
            raise OSError("模拟关闭失败")

    def factory(_case, mode, _repeat):
        provider = ComparisonProvider(mode)
        provider._client = BrokenClient()
        return provider

    output = tmp_path / "comparison"
    report = await run_comparison(
        output, factory, model="scripted-test", protocol="openai",
        cases=(SCOPE_CASE,), repeats=1,
    )
    assert report["summary"]["legacy"]["passed"] == 0
    saved = json.loads((
        output / "runs" / SCOPE_CASE.case_id / "legacy"
        / "repeat-01" / "report.json"
    ).read_text(encoding="utf-8"))
    assert saved["status"] == "error"
    assert "模拟关闭失败" in saved["errors"][-1]
    assert "模拟关闭失败" in (output / "comparison.md").read_text(encoding="utf-8")


def test_comparison_direct_cli_help_runs_from_project_root():
    result = subprocess.run(
        [sys.executable, "-X", "utf8", "scripts/eval_compare.py", "--help"],
        capture_output=True, text=True, encoding="utf-8", timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert "--repeats" in result.stdout


def sample_report(*, passed=True, error=False, input_tokens=100):
    return {
        "status": "error" if error else "passed" if passed else "failed",
        "checks": {
            "functional_passed": passed, "scope_passed": True,
            "agent_completed": True, "summary_exercised": True,
            "scope_in_snapshot": False,
        },
        "errors": ["故障"] if error else [],
        "usage": {
            "complete": input_tokens is not None,
            "input_tokens": input_tokens, "output_tokens": 10,
            "monetary_cost": 0.2 if input_tokens is not None else None,
        },
        "elapsed_seconds": 2,
    }


def test_metrics_count_failures_unknown_usage_and_all_repeat_stability():
    rows = [
        {"case_id": "first", "report": sample_report()},
        {"case_id": "first", "report": sample_report(passed=False)},
        {"case_id": "second", "report": sample_report(input_tokens=None)},
        {"case_id": "second", "report": sample_report(error=True)},
    ]
    summary = summarize_variant(rows)
    assert summary["acceptance_pass_rate_percent"] == 50.0
    assert summary["compression_continue_rate_percent"] == 50.0
    assert summary["all_repeats_passed_case_rate_percent"] == 0.0
    assert summary["unknown_input_token_runs"] == 1
    assert summary["total_input_tokens"] is None
    assert summary["known_input_tokens"] == 300
    assert summary["cost_per_success"] is None


def test_cost_and_tokens_per_success_include_failed_runs():
    rows = [
        {"case_id": "first", "report": sample_report()},
        {"case_id": "first", "report": sample_report(passed=False)},
    ]
    summary = summarize_variant(rows)
    assert summary["cost_per_success"] == 0.4
    assert summary["tokens_per_success"] == 220


def test_insufficient_compaction_does_not_count_as_successful_pressure_trial():
    report = sample_report()
    report['checks']['pressure_completed'] = False
    summary = summarize_variant([{'case_id': 'pressure', 'report': report}])
    assert summary['passed'] == 0
