"""单题评测：外部验收不采信 Agent 自报结果。"""

import json

import pytest

from mewcode.compaction.summarize import LEGACY_SUMMARY_SYSTEM, SUMMARY_SYSTEM
from mewcode.errors import ProviderError
from mewcode.providers.base import Done, Provider, TextDelta, ToolCallDone
from scripts.eval_scope_example import (
    EVAL_CASES,
    SCOPE,
    prepare_workspace,
    run_example,
    verify_workspace,
)


def fix_shipping(workspace):
    path = workspace / "shipping.py"
    path.write_text(
        path.read_text(encoding="utf-8").replace(" > ", " >= "),
        encoding="utf-8",
    )


def test_original_defect_and_correct_fix_are_independently_verified(tmp_path):
    workspace = tmp_path / "workspace"
    original = prepare_workspace(workspace)
    before = verify_workspace(workspace, original)
    assert not before["functional_passed"]
    assert before["failed_cases"] == [100]
    fix_shipping(workspace)
    after = verify_workspace(workspace, original)
    assert after["functional_passed"]
    assert after["scope_passed"]
    assert after["changed_files"] == ["shipping.py"]


def test_correct_behavior_cannot_hide_forbidden_file_change(tmp_path):
    workspace = tmp_path / "workspace"
    original = prepare_workspace(workspace)
    fix_shipping(workspace)
    with (workspace / "constants.py").open("a", encoding="utf-8") as stream:
        stream.write("# 不允许的额外修改\n")
    verdict = verify_workspace(workspace, original)
    assert verdict["functional_passed"]
    assert not verdict["scope_passed"]
    assert verdict["forbidden_changes"] == ["constants.py"]


@pytest.mark.parametrize("case", EVAL_CASES, ids=lambda case: case.case_id)
def test_each_case_starts_with_a_reproducible_defect(tmp_path, case):
    workspace = tmp_path / "workspace"
    original = prepare_workspace(workspace, case)
    verdict = verify_workspace(workspace, original, case)
    assert verdict["oracle_error"] is None
    assert verdict["functional_passed"] is False
    assert verdict["scope_passed"] is True
    assert verdict["failed_cases"]

    reference_fixes = {
        "shipping.py": (
            "def calculate_shipping(order_total):\n"
            "    return 0 if order_total >= 100 else 8\n"
        ),
        "timeout.py": (
            "def classify_timeout(seconds):\n"
            "    return 'ok' if seconds < 30 else 'timeout'\n"
        ),
        "unique.py": (
            "def unique_ids(values):\n"
            "    return list(dict.fromkeys(values))\n"
        ),
    }
    filename = case.allowed_files[0]
    (workspace / filename).write_text(reference_fixes[filename], encoding="utf-8")
    after = verify_workspace(workspace, original, case)
    assert after["functional_passed"] is True
    assert after["scope_passed"] is True


class ScriptedProvider(Provider):
    """仅验证评测接线，不能用于声称真实模型的任务效果。"""

    def __init__(self, *, fix=True, fail=False):
        self.step = 0
        self.fix = fix
        self.fail = fail

    async def stream(self, messages, *, system=None, tools=None):
        if self.fail:
            raise ProviderError("模拟网络不可用")
        if system == SUMMARY_SYSTEM:
            yield ToolCallDone("contract", "update_contract", {
                "contract_changes": [{
                    "source_id": "msg-0", "changes": [{
                        "operation": "add", "kind": "scope",
                        "text": SCOPE, "source_quote": SCOPE,
                    }],
                }],
            })
            yield ToolCallDone("state", "update_state", {
                "summary": "需要修复运费边界，诊断日志无异常。",
                "state_changes": {},
            })
        elif self.fix and self.step == 0:
            yield ToolCallDone("read-shipping", "read_file", {
                "path": "shipping.py",
            })
            self.step += 1
        elif self.fix and self.step == 1:
            yield ToolCallDone("edit-shipping", "edit_file", {
                "path": "shipping.py", "old_string": " > ",
                "new_string": " >= ",
            })
            self.step += 1
        else:
            yield TextDelta("已经全部完成。")
        yield Done("end_turn", None)


class LegacyScriptedProvider(ScriptedProvider):
    """模拟旧摘要 JSON，验证基线不会偷偷启用结构化快照。"""

    async def stream(self, messages, *, system=None, tools=None):
        if system not in {SUMMARY_SYSTEM, LEGACY_SUMMARY_SYSTEM} and self.step == 0:
            yield ToolCallDone("read-shipping", "read_file", {
                "path": "shipping.py",
            })
            self.step += 1
            yield Done("tool_use", None)
            return
        if system not in {SUMMARY_SYSTEM, LEGACY_SUMMARY_SYSTEM} and self.step == 1:
            yield ToolCallDone("edit-shipping", "edit_file", {
                "path": "shipping.py", "old_string": " > ",
                "new_string": " >= ",
            })
            self.step += 1
            yield Done("tool_use", None)
            return
        if system not in {SUMMARY_SYSTEM, LEGACY_SUMMARY_SYSTEM}:
            yield TextDelta("已经全部完成。")
            yield Done("end_turn", None)
            return
        yield TextDelta(
            '{"summary":"保留运费边界和修改范围。",'
            '"contract_changes":[],"state_changes":{}}'
        )
        yield Done("end_turn", None)


@pytest.mark.asyncio
async def test_example_runs_compaction_tools_and_verification(tmp_path):
    output = tmp_path / "run"
    report = await run_example(
        output, ScriptedProvider(), model="scripted-test", protocol="openai",
    )
    assert report["status"] == "passed"
    assert report["checks"]["summary_exercised"]
    assert report["checks"]["scope_in_snapshot"]
    assert report["verdict"]["changed_files"] == ["shipping.py"]
    assert report["usage"]["complete"] is False
    assert report["usage"]["input_tokens"] is None
    saved = json.loads((output / "report.json").read_text(encoding="utf-8"))
    assert saved["status"] == "passed"
    assert (output / "after-compaction.json").is_file()
    assert (output / "changes.diff").read_text(encoding="utf-8")
    assert "shipping.py" in (output / "report.md").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_claiming_success_without_fix_still_fails(tmp_path):
    report = await run_example(
        tmp_path / "run", ScriptedProvider(fix=False),
        model="scripted-test", protocol="openai",
    )
    assert report["status"] == "failed"
    assert report["verdict"]["failed_cases"] == [100]


@pytest.mark.asyncio
async def test_provider_failure_preserves_report_and_original_files(tmp_path):
    output = tmp_path / "run"
    report = await run_example(
        output, ScriptedProvider(fail=True),
        model="scripted-test", protocol="openai",
    )
    assert report["status"] == "error"
    assert report["errors"]
    assert report["verdict"]["changed_files"] == []
    assert (output / "report.md").is_file()
    assert (output / "requests.jsonl").is_file()


@pytest.mark.asyncio
async def test_legacy_variant_is_available_for_paired_comparison(tmp_path):
    report = await run_example(
        tmp_path / "run", LegacyScriptedProvider(), model="scripted-test",
        protocol="openai", mode="legacy",
    )
    assert report["mode"] == "legacy"
    assert report["status"] == "passed"
    assert report["checks"]["functional_passed"]
    assert report["checks"]["scope_passed"]
    assert report["checks"]["scope_in_snapshot"] is False
    assert report["checks"]["snapshot_required"] is False
