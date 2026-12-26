"""长任务评分契约。默认测试不联网、不执行被测代码。"""

import json

import pytest

from mewcode.evaluation.horizon.scoring import grader_input, score, verdict
from mewcode.evaluation.horizon.suite import Check, Project, Stage, select


def demo():
    stages = tuple(
        Stage(
            f"第{i}项",
            (Check(f"p{i}", {"a": i}, i, True), Check(f"h{i}", {"b": i}, i + 1)),
        )
        for i in range(1, 4)
    )
    return Project(
        "example",
        "dev",
        "示例",
        {"app.py": "initial"},
        {"app.py": "never expose this"},
        (Check("old", {}, "legacy", True),),
        stages,
    )


def test_progressive_visibility():
    task = demo()
    assert [c.name for c in task.checks(2)] == ["old", "p1", "h1", "p2", "h2"]
    assert [c.name for c in task.checks(2, public=True)] == ["old", "p1", "p2"]
    assert "第3项" not in task.prompt(2)
    assert "第2项" in task.prompt(2)
    packed = grader_input(task.files, task.checks(2))
    assert all(
        x not in packed for x in ("never expose this", "legacy", "h1", "expected")
    )
    assert json.loads(packed)["inputs"][-1] == {"b": 2}


def test_scores_distinguish_false_values_process_and_legacy():
    task = demo()
    checks = task.checks(1)
    good = score(checks, [{"value": "legacy"}, {"value": 1}, {"value": 2}])
    assert all(c["passed"] for c in good)
    assert not score(checks, [{"value": "legacy"}, {"value": True}, {"value": 2}])[1][
        "passed"
    ]
    assert not score((Check("id", {}, {"item": [1]}),), [{"value": {"item": [True]}}])[
        0
    ]["passed"]
    assert not score(checks, [{"value": "legacy"}, {"error": "timeout"}, {"value": 2}])[
        1
    ]["passed"]
    with pytest.raises(ValueError):
        score(checks, [])
    assert verdict(["completed"] * 3, good)["accepted"]
    assert not verdict(["completed", "max_iterations", "completed"], good)["accepted"]
    assert verdict(["completed"] * 3, None)["accepted"] is None
    assert not verdict(["completed"] * 3, [])["accepted"]
    assert not verdict(["completed"], good)["accepted"]


def test_visible_stage_no_solution_no_premature_cases():
    case = select("dev", ["inventory"])[0]
    assert len(case.files) >= 3 and len(case.stages) == 3
    assert len(case.checks(3)) >= 12
    assert case.reference != case.files
    assert "取消预留" not in case.prompt(1)
    with pytest.raises(ValueError):
        select("holdout", ["inventory"])


async def test_request_limit_covers_parallel_workers_and_network_errors(tmp_path):
    import asyncio

    import httpx

    from mewcode.config import Config
    from mewcode.errors import ProviderError
    from mewcode.evaluation.horizon.runner import Limits, Metered
    from mewcode.providers.base import Message

    calls = []

    async def receive(req):
        calls.append(req)
        await asyncio.sleep(0)
        raise httpx.ReadTimeout("no response")

    cfg = Config("openai", "example", "http://localhost:8000/v1", "test")
    limits = Limits(2, 1)
    async with httpx.AsyncClient(transport=httpx.MockTransport(receive)) as client:
        model = Metered(cfg, client, limits, tmp_path)

        async def worker():
            with pytest.raises(ProviderError):
                async for _ in model.stream([Message("user", "hello")], tools=[]):
                    pass

        await asyncio.gather(worker(), worker(), worker())
        assert len(calls) == 1
        limits.new_stage()
        await worker()
        limits.new_stage()
        await worker()
        assert len(calls) == 2 and limits.used == 2


async def test_solver_can_only_touch_workspace_files(tmp_path):
    from mewcode.evaluation.horizon.runner import permissions
    from mewcode.tools import default_registry

    policy = permissions(tmp_path, demo())
    tools = default_registry()
    for name in ("read_file", "write_file", "edit_file"):
        for path in ("../answer.py", "another.py", "/root/.env", ".mewcode/x.py"):
            assert (
                await policy.decide(tools.get(name), {"path": path}, None)
            ).action == "deny"
        assert (
            await policy.decide(tools.get(name), {"path": "app.py"}, None)
        ).action == "allow"
    assert (
        await policy.decide(tools.get("run_command"), {"command": "whoami"}, None)
    ).action == "deny"


def test_config_is_explicit_and_archives_no_secrets(tmp_path):
    from mewcode.evaluation.horizon.runner import arguments, configuration

    path = tmp_path / "conn.yaml"
    path.write_text(
        "protocol: openai\nmodel: fixture\nbase_url: https://test.example/v1\napi_key: fixture-key\nsystem_prompt: do-not-use\n"
    )
    args = [
        "run",
        "--config",
        str(path),
        "--output",
        str(tmp_path / "suite"),
        "--max-calls",
        "18",
        "--stage-calls",
        "6",
    ]
    with pytest.raises(ValueError):
        configuration(arguments(args), "auto")
    cfg = configuration(arguments([*args, "--allow-remote"]), "auto")
    assert cfg.model == "fixture" and cfg.system_prompt is None
    assert cfg.collaboration.mode == "auto"
    assert (
        configuration(arguments([*args, "--allow-remote"]), "solo").collaboration.mode
        == "off"
    )


def test_provider_error_categories_do_not_publish_gateway_payload():
    from mewcode.errors import ProviderError
    from mewcode.evaluation.horizon.runner import failure_kind

    assert failure_kind(ProviderError("HTTP 503: should never echo")) == "http_503"
    assert (
        failure_kind(ProviderError("工具 edit_file 参数 JSON 解析失败: ..."))
        == "invalid_tool"
    )
    assert (
        failure_kind(ProviderError("HTTP 400: exceed context length"))
        == "context_overflow"
    )
    assert failure_kind(ProviderError("API error: credential")) == "upstream_error"


def test_no_later_repair_can_hide_a_missed_delivery():
    from mewcode.evaluation.horizon.scoring import final_verdict

    passed = [{"passed": True}]
    stages = [{"reason": "completed", "checks": passed} for _ in range(3)]
    stages[1] = {"reason": "completed", "checks": [{"passed": False}]}
    assert not final_verdict(stages)["accepted"]
    assert final_verdict(stages)["checks_passed"]
    assert final_verdict(stages)["delivered_stages"] == 2
    assert (
        final_verdict([{"reason": "unavailable", "checks": None}])["accepted"] is None
    )
