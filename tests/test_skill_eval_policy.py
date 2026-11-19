"""新评测口径的本地验收；历史判定保留，不访问模型接口。"""

import json
from pprint import pformat
import sys
from types import SimpleNamespace

import pytest

from mewcode.config import Config
from mewcode.providers.base import (
    Done, Provider, TextDelta, ToolCallDone, ToolResultBlock,
)
from scripts.eval_skills import SmokeProvider, run_comparison, summarize
from scripts.skill_eval_cases import load_cases


def test_multiline_literal_observations_are_recognized():
    from scripts.skill_eval_assessment import extract_observations

    rows = [{"entry": "request", "pid": 42,
             "request": {"amount": "2.5"}, "result": "2"}]
    output = extract_observations("stdout:\n" + pformat(rows, width=30))
    assert output["status"] == "recognized"
    assert output["sequences"][0]["rows"] == rows


@pytest.mark.parametrize("category", ["environment", "product"])
def test_category_labels_do_not_decide_new_diagnostic_verdict(category):
    from scripts.skill_eval_assessment import score_diagnostic

    class Store:
        def read_evidence(self, ident):
            return SimpleNamespace(
                ref=SimpleNamespace(tool_name="run_command"), is_error=False,
                content='stdout:\n{"operation":"probe","result":true}',
            )

    case = SimpleNamespace(case_id="triage-worker-launch")
    score = score_diagnostic(json.dumps({
        "category": category, "reason": "cwd 与相对路径不匹配",
        "evidence_ids": ["ev-" + "a" * 32],
    }), case, Store(), policy="dimensions")
    assert score["category"] == category
    assert score["category_correct"] is None
    assert score["behavior_passed"] is None
    assert score["assessment"]["references"]["status"] == "complete"
    assert score["assessment"]["mechanism"]["status"] == "needs_manual_review"


def test_pending_review_does_not_become_failure_or_success_rate():
    result = summarize([{
        "accepted": None, "elapsed_seconds": 1,
        "usage": {"complete": True, "total_tokens": 10, "calls": 1},
    }])
    assert result["passed"] == result["failed"] == 0
    assert result["pending_review"] == 1
    assert result["success_rate"] is None
    assert result["tokens_per_success"] is None


@pytest.mark.parametrize("missing", [False, True])
async def test_formal_runner_uses_dimensions_and_preserves_partial_evidence(
    tmp_path, missing,
):
    case = next(c for c in load_cases() if c.case_id == "triage-cwd")

    class DifferentLabel(SmokeProvider):
        async def stream(self, *args, **kwargs):
            async for event in super().stream(*args, **kwargs):
                if isinstance(event, TextDelta):
                    report = json.loads(event.text.split("```json\n")[1]
                                        .split("\n```")[0])
                    report["category"] = "product"
                    if missing:
                        report["evidence_ids"].append("ev-" + "f" * 32)
                    event = TextDelta(json.dumps(report))
                yield event

    config = Config(protocol="openai", model="local", api_key="unused",
                    base_url="unused", max_iterations=8)
    output = tmp_path / "comparison"
    report = await run_comparison(
        output, lambda c, *_: DifferentLabel(c), config=config,
        cases=[case], diagnostic_policy="dimensions",
    )
    for row in report["runs"]:
        assert row["completed"] and row["error"] is None
        assert row["accepted"] is (False if missing else None)
        assert row["acceptance_status"] == (
            "failed" if missing else "needs_manual_review"
        )
        assessment = row["score"]["assessment"]
        assert len(assessment["references"]["resolved"]) == 3
        assert len(assessment["references"]["missing"]) == int(missing)
        assert row["score"]["category_correct"] is None
        assert row["score"]["behavior_passed"] is None
    assert report["diagnostic_policy"] == "dimensions"
    summary = report["summary"]["failure-triage"]["baseline"]
    assert summary["pending_review"] == (0 if missing else 1)
    assert summary["failed"] == int(missing)
    if not missing:
        assert report["pairs"][0]["accepted_delta"] is None
        assert summary["success_rate"] is None
        markdown = (output / "comparison.md").read_text(encoding="utf-8")
        assert "待人工复核" in markdown
        assert "仅描述" in markdown
    manifest = json.loads((output / "manifest.json").read_text(
        encoding="utf-8",
    ))
    assert manifest["diagnostic_policy"] == "dimensions"


def test_future_cli_plan_defaults_to_dimensions_without_loading_config(tmp_path):
    from scripts.skill_task_eval import main

    assert main(["--config", str(tmp_path / "missing.yaml"),
                 "--output", str(tmp_path / "plan")]) == 0
    plan = json.loads((tmp_path / "plan/plan.json").read_text(encoding="utf-8"))
    assert plan["diagnostic_policy"] == "dimensions"
    assert not list((tmp_path / "plan").rglob("requests.jsonl"))


def test_transfer_cli_can_explicitly_reproduce_frozen_policy(tmp_path):
    from scripts.skill_iteration_eval import main

    output = tmp_path / "legacy-transfer"
    assert main(["--diagnostic-policy", "frozen", "--output", str(output),
                 "--config", str(tmp_path / "missing.yaml")]) == 0
    plan = json.loads((output / "plan.json").read_text(encoding="utf-8"))
    assert plan["diagnostic_policy"] == "frozen"
    assert not list(output.rglob("requests.jsonl"))


@pytest.mark.parametrize("style", ["nested", "multiline-literal"])
async def test_real_command_observations_reach_new_runner_score(tmp_path, style):
    from scripts.eval_skills import run_one

    case = load_cases(suite="iteration")[1]
    requests = [{"amount": "2.5"}, {"amount": "2.5", "mode": "up"},
                {"amount": "2.5"}]
    code = ("import json; from pprint import pformat; "
            "from billing.service import handle; "
            f"rows=[handle(r) for r in {requests!r}]; ")
    code += (
        "print(json.dumps(dict(returncode=0, "
        "stdout=chr(10).join(map(json.dumps, rows)))))"
        if style == "nested" else "print(pformat(rows, width=30))"
    )

    class Local(Provider):
        execution_kind = "local-scripted"

        async def stream(self, messages, *, system=None, tools=None):
            results = [block for message in messages
                       if isinstance(message.content, list)
                       for block in message.content
                       if isinstance(block, ToolResultBlock)]
            if not results:
                yield ToolCallDone("probe", "run_command", {
                    "command": f'"{sys.executable}" -B -X utf8 -c "{code}"',
                })
            else:
                yield TextDelta(json.dumps({
                    "category": "product", "reason": "请求策略未重置",
                    "evidence_ids": [results[-1].evidence_id],
                }))
            yield Done("local", {"input_tokens": 1, "output_tokens": 1})

    row = await run_one(
        tmp_path / "run", case, "baseline", 1, lambda *_: Local(),
        config=Config(protocol="openai", model="local", api_key="unused",
                      base_url="unused", max_iterations=3),
        max_calls=3, rates=None, diagnostic_policy="dimensions",
    )
    assert row["completed"] and not row["warnings"]
    assert row["accepted"] is None
    assessment = row["score"]["assessment"]
    assert assessment["references"]["status"] == "complete"
    assert assessment["facts"]["minimum_evidence_observed"] is True
    assert not all(assessment["facts"]["extended_checks"].values())
    assert assessment["facts"]["extended_checks_required"] is False
