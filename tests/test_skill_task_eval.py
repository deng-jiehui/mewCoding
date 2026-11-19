"""T4.3 完整任务评测的指标与真实请求边界；本地不调用远端。"""

import json
import sys

import httpx
import pytest

from mewcode.config import Config
from mewcode.errors import ProviderError
from mewcode.providers.base import (
    Done, Provider, TextDelta, ToolCallDone, ToolResultBlock,
)
from mewcode.tools import default_registry
from mewcode.tools.base import ToolContext
from scripts.eval_skills import SmokeProvider, run_comparison
from scripts.skill_eval_cases import load_cases, prepare_workspace


def fixture_case(ident):
    return next(c for c in load_cases() if c.case_id == ident)


def config():
    return Config(protocol="openai", model="local", api_key="not-saved",
                  base_url="unused", max_iterations=10)


async def test_first_candidate_is_archived_without_becoming_model_feedback(
    tmp_path,
):
    case = fixture_case("repair-alias")

    class TwoCandidates(SmokeProvider):
        async def stream(self, messages, *, system=None, tools=None):
            text = json.dumps([m.content for m in messages], default=str)
            ids = {block.tool_use_id for message in messages
                   if isinstance(message.content, list)
                   for block in message.content
                   if isinstance(block, ToolResultBlock)}
            if "first-wrong" not in ids:
                yield ToolCallDone("first-wrong", "edit_file", {
                    "path": "request_options.py",
                    "old_string": self.sample["old_string"],
                    "new_string": self.sample["old_string"].replace(
                        "30", "31",
                    ),
                })
            elif "second-fixed" not in ids:
                yield ToolCallDone("second-fixed", "edit_file", {
                    "path": "request_options.py",
                    "old_string": self.sample["old_string"].replace(
                        "30", "31",
                    ),
                    "new_string": self.sample["new_string"],
                })
            else:
                assert "first-candidate" not in text
                assert "oracle_exit_code" not in text
                yield TextDelta("完成候选修改。")
            yield Done("local", {"input_tokens": 10, "output_tokens": 2})

    report = await run_comparison(
        tmp_path / "two-candidates", lambda c, *_: TwoCandidates(c),
        config=config(), cases=[case], max_calls=10,
    )
    for row in report["runs"]:
        assert row["accepted"]
        assert row["first_candidate_passed"] is False
        snapshot = row["metrics"]["initial_edit_snapshot"]
        assert snapshot["passed"] is False
        assert snapshot["metric"] == "initial_edit_snapshot"
        assert snapshot["repair_attempt_boundary"] is False
        assert row["metrics"]["modification_events"] == 2
        run = tmp_path / "two-candidates" / row["artifact_path"]
        archived = run / "first-candidate/request_options.py"
        assert "31" in archived.read_text(encoding="utf-8")
        assert row["usage"]["calls"] == 3
    summary = report["summary"]["regression-fix"]["baseline"]
    assert summary["first_candidate"] == {
        "passed": 0, "total": 1, "observed": 1, "missing": 0,
    }


async def test_failed_probe_is_valid_and_reverted_edit_is_tracked(
    tmp_path,
):
    from scripts.skill_eval_metrics import TaskMetrics

    case = fixture_case("triage-cwd")
    workspace = tmp_path / "workspace"
    initial = prepare_workspace(workspace, case)
    metrics = TaskMetrics(workspace, case, initial, tmp_path)
    ctx = ToolContext(cwd=workspace)
    ctx.tool_observers.append(metrics.observe)
    registry = default_registry()
    await registry.execute(ctx, "run_command", {
        "command": case.commands()[0],
    })
    await registry.execute(ctx, "read_file", {})
    await registry.execute(ctx, "edit_file", {
        "path": "app/local_target.py", "old_string": "True",
        "new_string": "False",
    })
    await registry.execute(ctx, "edit_file", {
        "path": "app/local_target.py", "old_string": "False",
        "new_string": "True",
    })
    result = metrics.result()
    assert result["invalid_tool_calls"] == 1
    assert result["modification_events"] == 2
    assert result["modified_files"] == ["app/local_target.py"]
    assert not result["diagnostic_scope_passed"]


async def test_task_summary_reports_real_tools_and_first_candidate(tmp_path):
    case = fixture_case("repair-alias")
    report = await run_comparison(
        tmp_path / "smoke", lambda c, *_: SmokeProvider(c),
        config=config(), cases=[case], max_calls=10,
    )
    for row in report["runs"]:
        assert row["first_candidate_passed"] is True
        assert row["metrics"]["tool_calls"] >= 4
        assert row["metrics"]["candidate_judging_seconds"] > 0
    assert report["summary"]["regression-fix"]["skill"][
        "first_candidate"
    ]["passed"] == 1
    assert report["pairs"][0]["calls_delta"] == 0


async def test_provider_error_stops_real_batch_without_fabricating_pairs(
    tmp_path,
):
    class Broken(Provider):
        async def stream(self, *args, **kwargs):
            raise ProviderError("HTTP 503: local-test")
            yield

    report = await run_comparison(
        tmp_path / "stopped", lambda *_: Broken(), config=config(),
        cases=load_cases("validation"), max_calls=10,
        stop_on_provider_error=True,
    )
    assert len(report["runs"]) == 1
    assert report["requests"] == 1
    assert report["stopped"]["reason"] == "provider_error"
    assert all(pair["status"] == "incomplete" for pair in report["pairs"])
    assert (tmp_path / "stopped/comparison.md").exists()


def test_task_cli_preview_is_offline_and_freezes_authorized_scope(tmp_path):
    from scripts.skill_task_eval import main

    output = tmp_path / "preview"
    assert main(["--suite", "v1", "--output", str(output)]) == 0
    plan = json.loads((output / "plan.json").read_text(encoding="utf-8"))
    assert plan["tasks"] == 4
    assert plan["max_total_requests"] == 40
    assert plan["model"] == "gpt-6-luna"
    assert plan["split"] == "validation"
    assert not list(output.rglob("requests.jsonl"))
    with pytest.raises(FileExistsError):
        main(["--suite", "v1", "--output", str(output)])


async def test_real_adapter_closes_each_stream_and_rejects_filtered_completion(
    monkeypatch,
):
    from scripts.skill_task_eval import TaskEvaluationProvider

    created = []

    class FakeOpenAI:
        def __init__(self, cfg):
            self._client = httpx.AsyncClient()
            self._cfg = cfg
            created.append(self)

        async def stream(self, *args, **kwargs):
            yield Done("content_filter", {"input_tokens": 10,
                                          "output_tokens": 0})

    monkeypatch.setattr(
        "scripts.skill_task_eval.BoundedTaskOpenAI", FakeOpenAI,
    )
    provider = TaskEvaluationProvider(config())
    for _ in range(2):
        with pytest.raises(ProviderError, match="content_filter"):
            _ = [event async for event in provider.stream([])]
    assert len(created) == 2
    assert all(inner._client.is_closed for inner in created)


async def test_diagnostic_edit_then_revert_cannot_pass_final_acceptance(
    tmp_path,
):
    case = fixture_case("triage-cwd")

    class Reverting(SmokeProvider):
        async def stream(self, messages, *, system=None, tools=None):
            ids = {block.tool_use_id for message in messages
                   if isinstance(message.content, list)
                   for block in message.content
                   if isinstance(block, ToolResultBlock)}
            if "modify" not in ids or "restore" not in ids:
                restoring = "modify" in ids
                if restoring:
                    content = case.files["app/local_target.py"].encode().hex()
                    code = ("from pathlib import Path; "
                            "Path('app/local_target.py').write_bytes("
                            f"bytes.fromhex('{content}'))")
                    yield ToolCallDone("restore", "run_command", {
                        "command": f'"{sys.executable}" -B -c "{code}"',
                    })
                else:
                    yield ToolCallDone("modify", "edit_file", {
                        "path": "app/local_target.py", "old_string": "True",
                        "new_string": "False",
                    })
                yield Done("local", {"input_tokens": 10, "output_tokens": 2})
            else:
                async for event in super().stream(
                    messages, system=system, tools=tools,
                ):
                    yield event

    report = await run_comparison(
        tmp_path / "reverted", lambda c, *_: Reverting(c),
        config=config(), cases=[case], max_calls=10,
    )
    for row in report["runs"]:
        assert row["score"]["behavior_passed"]
        assert row["score"]["scope_passed"]
        assert not row["accepted"]
        assert row["metrics"]["modification_events"] == 2


def test_task_request_has_output_limit_and_default_provider_is_unchanged():
    from scripts.skill_task_eval import BoundedTaskOpenAI
    from mewcode.providers.openai import OpenAIProvider

    cfg = config()
    cfg.max_tokens = 1536
    bounded = BoundedTaskOpenAI(cfg)
    original = OpenAIProvider(cfg)
    try:
        assert bounded._payload([], None, None)["max_tokens"] == 1536
        assert "max_tokens" not in original._payload([], None, None)
    finally:
        import asyncio

        asyncio.run(bounded._client.aclose())
        asyncio.run(original._client.aclose())
