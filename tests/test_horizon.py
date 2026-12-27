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


def test_unavailable_batch_is_not_waiting_for_human_review(tmp_path):
    from mewcode.evaluation.horizon.scoring import final_verdict
    from mewcode.evaluation.service import EvaluationService

    status = final_verdict([{"reason": "unavailable", "checks": None}])
    row = {"case_id": "offline", "group": "auto", **status}
    (tmp_path / "results.json").write_text(json.dumps([row]), "utf-8")
    service = EvaluationService(tmp_path / "state")
    batch = service.import_batch(tmp_path)
    run = service.batch(batch["batch_id"])["runs"][0]
    assert run["assessment"]["status"] == "unavailable"
    assert run["assessment"]["solved"] is None


def test_repeatable_process_isolation_and_invalid_output():
    import os

    from mewcode.evaluation.horizon.scoring import grade, resolve_image

    if not (image := os.environ.get("MEW_TEST_HORIZON_IMAGE")):
        pytest.skip("需要显式指定已下载的 Python 3.12 Docker 镜像")
    fixture = """
from pathlib import Path
import sys
def execute(data):
    if data:
        print('NaN')
        sys.exit(0)
    marker = Path("scratch")
    first = not marker.exists()
    marker.touch()
    return first
"""
    checks = (Check("a", {}, True), Check("b", {}, True), Check("c", {"x": 2}, 1))
    rows = grade({"app.py": fixture}, checks, resolve_image(image))
    assert [r["passed"] for r in rows] == [True, True, False]
    assert "detail" not in rows[-1]


def test_solver_file_limit_is_not_a_docker_outage():
    from mewcode.evaluation.horizon.scoring import grade

    rows = grade({"app.py": "x" * 100001}, demo().legacy, "no-image-needed")
    assert not rows[0]["passed"]
    assert "100000" in rows[0]["detail"]


def test_freeze_only_runtime_and_keep_current_evaluator(tmp_path):
    import io
    import zipfile

    from mewcode.evaluation.horizon.freeze import materialize, runtime_digest

    def bundle(name):
        raw = io.BytesIO()
        with zipfile.ZipFile(raw, "w") as archive:
            archive.writestr("src/mewcode/evaluation/horizon/suite.py", "old")
            archive.writestr("src/mewcode/__init__.py", "old")
            archive.writestr(name, "agent")
        return raw.getvalue()

    target = tmp_path / "clean"
    materialize(bundle("src/mewcode/agent/loop.py"), target)
    dest = target / "mewcode"
    assert (dest / "__init__.py").read_text() == "old"
    assert (dest / "agent/loop.py").read_text() == "agent"
    suite = dest / "evaluation/horizon/suite.py"
    assert "class Project" in suite.read_text("utf-8")
    digest = runtime_digest(dest)
    suite.write_text("modified")
    assert runtime_digest(dest) == digest
    (dest / "agent/loop.py").write_text("new")
    assert runtime_digest(dest) != digest
    with pytest.raises(FileExistsError):
        materialize(bundle("src/mewcode/agent/loop.py"), target)
    for i, name in enumerate(
        ("../oops", "src/mewcode/../oops", "src/other/key.py", "src/mewcode/C:/a.py")
    ):
        with pytest.raises(ValueError):
            materialize(bundle(name), tmp_path / str(i))
    assert not (tmp_path / "oops").exists()


def test_local_and_remote_are_distinct_even_with_identical_model_name():
    from mewcode.evaluation.horizon.freeze import endpoint_type

    assert endpoint_type("https://test.example/v1") == "remote"
    assert endpoint_type("http://[::1]:9000/v1") == "local"


@pytest.mark.parametrize(
    "kind,retry",
    [
        ("ConnectError", True),
        ("ConnectTimeout", True),
        ("ReadTimeout", False),
        ("WriteError", False),
    ],
)
async def test_connection_retry_is_limited_to_before_sending(tmp_path, kind, retry):
    import httpx

    from mewcode.config import Config
    from mewcode.errors import ProviderError
    from mewcode.evaluation.horizon.runner import Limits, Metered
    from mewcode.providers.base import Message

    seen = []

    async def receive(req):
        seen.append(req)
        if len(seen) == 1:
            raise getattr(httpx, kind)("private")
        return httpx.Response(
            200, text='data: {"choices":[{"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
        )

    cfg = Config("openai", "example", "https://test.example/v1", "test")
    async with httpx.AsyncClient(transport=httpx.MockTransport(receive)) as client:
        model = Metered(cfg, client, Limits(3, 2), tmp_path, connect_retries=2)
        assert model.remaining_requests == 2

        async def invoke():
            return [e async for e in model.stream([Message("user", "hello")])]

        if retry:
            assert (await invoke())[-1].stop_reason == "stop"
            assert (
                len(seen) == 2 and model.remaining_requests == 0 and model.failures == 0
            )
            assert model.calls[0]["retried"]
            with pytest.raises(ProviderError):
                await invoke()
            assert len(seen) == 2
        else:
            with pytest.raises(ProviderError) as error:
                await invoke()
            assert "private" not in str(error.value)
            assert len(seen) == 1 and model.failures == 1


async def test_dropped_stream_is_not_a_completed_run(tmp_path):
    import httpx

    from mewcode.config import Config
    from mewcode.errors import ProviderError
    from mewcode.evaluation.horizon.runner import Limits, Metered
    from mewcode.providers.base import Message

    async def receive(req):
        return httpx.Response(
            200, text='data: {"choices":[{"delta":{"content":"partial"}}]}\n\n'
        )

    cfg = Config("openai", "example", "https://test.example/v1", "test")
    async with httpx.AsyncClient(transport=httpx.MockTransport(receive)) as client:
        model = Metered(cfg, client, Limits(3, 3), tmp_path, connect_retries=1)
        with pytest.raises(ProviderError):
            async for _ in model.stream([Message("user", "hello")]):
                pass
        assert len(model.calls) == 1 and model.failures == 1
        assert model.calls[0]["status"] == "incomplete_stream"


def test_freeze_pins_evaluation_code_separately_and_includes_dependencies(tmp_path):
    import io
    import zipfile

    from mewcode.evaluation.horizon.freeze import evaluator_digest, materialize

    def bundle(tag):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr("src/mewcode/__init__.py", tag)
            archive.writestr("src/mewcode/agent/loop.py", tag)
            for name in ("runner.py", "suite.py", "scoring.py"):
                archive.writestr("src/mewcode/evaluation/horizon/" + name, tag)
            archive.writestr("src/mewcode/evaluation/verified/driver.py", tag)
        return data.getvalue()

    target = tmp_path / "paired"
    materialize(bundle("candidate"), target, evaluation=bundle("control"))
    package = target / "mewcode"
    assert (package / "agent/loop.py").read_text() == "candidate"
    assert (package / "evaluation/verified/driver.py").read_text() == "control"
    assert evaluator_digest(package / "evaluation/horizon") != evaluator_digest()
    target = tmp_path / "latest"
    materialize(bundle("candidate"), target)
    lock = target / "mewcode/evaluation/verified/long-dependencies.json"
    assert lock.is_file() and "micromamba" in lock.read_text("utf8")


def test_grader_traceback_paths_do_not_randomize_public_feedback():
    from mewcode.evaluation.horizon.suite import Check

    check = Check("转换", {"text": "foo"}, 1, public=True)
    errors = [
        {
            "error": f'Traceback:\n  File "/work/tmp{part}/parser.py", line 18, in run\nValueError'
        }
        for part in ("a_b39p82", "cdzk8fwu")
    ]
    rows = [score([check], [error])[0] for error in errors]
    assert rows[0] == rows[1]
    assert not rows[0]["passed"] and "parser.py" in rows[0]["detail"]
    assert "line 18" in rows[0]["detail"] and "tmpa_b" not in rows[0]["detail"]
    assert "/work/tmpa_b" in errors[0]["error"]


def test_grader_only_masks_temporary_trace_frames_not_answers_or_user_data():
    from mewcode.evaluation.horizon.suite import Check

    text = '  File "/work/tmpabcdef01/main.py", line 5, in job'
    other = text.replace("tmpabcdef01", "tmp12345678")
    check = Check("路径", {"source": text}, text, public=True)
    assert score([check], [{"value": text}])[0]["passed"]
    mismatch = score([check], [{"value": other}])[0]
    assert not mismatch["passed"] and "tmp12345678" in mismatch["detail"]
    private = Check("隐藏", {}, None)
    assert "detail" not in score([private], [{"error": text}])[0]
    row = score([check], [{"error": text}])[0]
    assert row["detail"].count("tmpabcdef01") == 2
    for value in (
        "ValueError: /work/tmpabcdef01/main.py",
        '  File "/work/tmpabcdef01/sub/module.py", line 8',
        '  File "/home/tmpabcdef01/main.py", line 1',
        '  File "/work/tmpabc/main.py", line 9',
        '  File "/work/tmpabcdef01/other.txt", line 7',
    ):
        error = score([Check("错误", {}, 1, public=True)], [{"error": value}])[0]
        assert "tmpabc" in error["detail"]
