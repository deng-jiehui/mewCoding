"""公开仓库题与官方评分资产分离，环境故障不能算求解失败。"""

import json
from pathlib import Path

import pytest

from mewcode.evaluation.model import BatchDraft, Variant
from mewcode.evaluation.service import EvaluationService


def instance():
    return {
        "instance_id": "psf__requests-1000",
        "repo": "psf/requests",
        "base_commit": "a" * 40,
        "version": "2.3",
        "problem_statement": "修复重定向时丢失查询参数的问题。",
        "hints_text": "不要提供给模型的后续讨论",
        "patch": "SECRET_GOLD_PATCH",
        "test_patch": "SECRET_TEST_PATCH",
        "FAIL_TO_PASS": ["SECRET_FAIL_TEST"],
        "PASS_TO_PASS": ["SECRET_PASS_TEST"],
    }


def install(root):
    from mewcode.evaluation.swebench import install_dataset

    return install_dataset(
        root, [instance()], revision="b" * 40, split="dev",
        source_url="https://example.invalid/frozen.parquet",
        source_sha256="c" * 64,
        images={"psf__requests-1000": {
            "reference": "swebench/sweb.eval.x86_64.psf__requests-1000:latest",
            "image_id": "sha256:" + "d" * 64,
            "harness_image_id": "sha256:" + "e" * 64,
        }},
    )


def test_public_cases_exclude_reference_patch_and_hidden_tests(tmp_path):
    from mewcode.evaluation.cases import list_suites, load_cases

    install(tmp_path)
    suite = next(
        s for s in list_suites(dataset_root=tmp_path)
        if s["suite_id"] == "swebench-lite"
    )
    serialized = json.dumps(suite, ensure_ascii=False)
    assert "SECRET_" not in serialized
    assert "后续讨论" not in serialized
    case = load_cases("swebench-lite", dataset_root=tmp_path)[0]
    assert case.user_prompt() == instance()["problem_statement"]
    assert case.judge["base_commit"] == "a" * 40
    assert case.split == "development"
    assert case.files == {}


def test_plan_freezes_grading_assets_without_exposing_them(tmp_path):
    root = tmp_path / "state"
    manifest = install(root / "datasets")
    (root / "datasets/swebench-lite/verification.json").write_text(json.dumps({
        "cases": {"psf__requests-1000": {
            "status": "passed", "case_sha256": manifest["cases"][0]["sha256"],
        }},
    }), encoding="utf-8")
    config = tmp_path / "config.yaml"
    config.write_text(
        "protocol: openai\nmodel: local-test\n"
        "base_url: http://127.0.0.1:1\napi_key: unused\n",
        encoding="utf-8",
    )
    service = EvaluationService(root)
    batch = service.plan(BatchDraft(
        suite="swebench-lite", case_ids=["psf__requests-1000"],
        variants=[Variant(name="baseline")],
        mode="real", config_path=str(config), max_total_calls=0,
    ))
    assert batch["status"] == "planned"
    assert "SECRET_" not in json.dumps(batch)
    assert service.store.calls(batch["batch_id"]) == 0
    grading = Path(batch["snapshot"]["root"]).parent / "grading"
    frozen = grading / "psf__requests-1000.json"
    assert json.loads(frozen.read_text(encoding="utf-8"))["patch"] == (
        "SECRET_GOLD_PATCH"
    )
    original = root / "datasets/swebench-lite/grading/psf__requests-1000.json"
    original.write_text("{}", encoding="utf-8")
    assert "SECRET_GOLD_PATCH" in frozen.read_text(encoding="utf-8")
    run = service.store.runs(batch["batch_id"])[0]
    assert run["source_family"] == "swebench:psf__requests-1000"
    detail = service.result(run["run_id"])
    assert "SECRET_" not in json.dumps(detail)


def test_task_api_returns_local_dataset_without_private_assets(tmp_path):
    from fastapi.testclient import TestClient
    from mewcode.evaluation.web import create_app

    root = tmp_path / "state"
    install(root / "datasets")
    with TestClient(create_app(root)) as client:
        response = client.get("/api/suites")
        assert response.status_code == 200
        assert "SECRET_" not in response.text
        suite = next(s for s in response.json() if s["suite_id"] == "swebench-lite")
        assert suite["cases"][0]["source"]["dataset_revision"] == "b" * 40


def test_real_run_requires_successful_official_calibration(tmp_path):
    root = tmp_path / "state"
    install(root / "datasets")
    service = EvaluationService(root)
    with pytest.raises(ValueError, match="校验"):
        service.plan(BatchDraft(
            suite="swebench-lite", case_ids=["psf__requests-1000"],
            variants=[Variant(name="baseline")], mode="real",
            config_path="not-read-until-calibrated.yaml",
        ))


@pytest.mark.parametrize("kwargs", [
    {"mode": "scripted"},
    {"variants": [Variant(name="skill", group="skill")]},
])
def test_swebench_rejects_unsupported_execution_modes(kwargs):
    values = {
        "suite": "swebench-lite", "case_ids": ["psf__requests-1000"],
        "mode": "real", "config_path": "config.yaml",
        "variants": [Variant(name="baseline")],
    }
    with pytest.raises(ValueError):
        BatchDraft(**{**values, **kwargs})


async def test_container_command_uses_linux_and_preserves_exit_code(
    tmp_path, monkeypatch,
):
    from mewcode.evaluation.swebench_runtime import ContainerCommandTool
    from mewcode.tools.base import ToolContext
    import mewcode.evaluation.swebench_runtime as runtime

    received = []

    async def process(*args, **kwargs):
        received.append(args)

        class Process:
            returncode = 7

            async def communicate(self):
                return b"container stdout", b"container stderr"

        return Process()

    monkeypatch.setattr(runtime.asyncio, "create_subprocess_exec", process)
    result = await ContainerCommandTool("mew-swe-test").run(
        ToolContext(cwd=tmp_path), "printf 'hello'; exit 7", timeout=12,
    )
    assert received[0][:5] == ("docker", "exec", "-w", "/testbed", "mew-swe-test")
    assert "printf 'hello'; exit 7" in received[0][-1]
    assert "conda activate testbed" in received[0][-1]
    assert result.exit_code == 7
    assert "container stdout" in result.content


def test_infrastructure_report_is_not_an_agent_failure():
    from mewcode.evaluation.swebench import official_score

    score = official_score({"psf__requests-1000": {
        "resolved": False, "infra_failure": True,
    }}, "psf__requests-1000")
    assert score["behavior_passed"] is None
    assert score["judge_error"]


def test_official_grading_runs_in_linux_container(tmp_path, monkeypatch):
    import subprocess
    import mewcode.evaluation.swebench_runtime as runtime

    row = instance()
    grading = tmp_path / "instance.json"
    grading.write_text(json.dumps(row), encoding="utf-8")
    patch = tmp_path / "model.patch"
    patch.write_bytes(b"diff --git a/a.py b/a.py\n")
    output = tmp_path / "official"
    commands = []

    def run(args, **kwargs):
        commands.append(args)
        (output / "report.json").write_text(json.dumps({row["instance_id"]: {
            "resolved": True, "tests_status": {
                "FAIL_TO_PASS": {"success": ["test_a"], "failure": []},
            },
        }}), encoding="utf-8")
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(runtime.subprocess, "run", run)
    score = runtime.grade_patch(
        grading, patch, output, "sha256:task-image",
        harness_image="sha256:official-harness", timeout=25,
    )
    assert score["behavior_passed"] is True
    command = commands[0]
    assert command[:3] == ["docker", "run", "--rm"]
    assert "sha256:official-harness" in command
    assert "/var/run/docker.sock:/var/run/docker.sock" in command
    assert "/grading-instance.json" in command
    assert "/output/model.patch" in command
    assert (output / "model.patch").read_bytes() == patch.read_bytes()


def test_official_container_failure_stays_unavailable(tmp_path, monkeypatch):
    import subprocess
    import mewcode.evaluation.swebench_runtime as runtime

    grading = tmp_path / "instance.json"
    grading.write_text(json.dumps(instance()), encoding="utf-8")
    patch = tmp_path / "empty.patch"
    patch.write_bytes(b"")
    monkeypatch.setattr(runtime.subprocess, "run", lambda args, **kwargs:
                        subprocess.CompletedProcess(args, 125))
    score = runtime.grade_patch(
        grading, patch, tmp_path / "official", "sha256:task-image",
        harness_image="sha256:harness-image",
    )
    assert score["behavior_passed"] is None
    assert score["judge_error"]


@pytest.mark.parametrize(("gold", "negative", "status"), [
    ({"behavior_passed": True}, {"behavior_passed": False}, "passed"),
    ({"behavior_passed": True}, {"behavior_passed": None,
                                "judge_error": "test did not start"}, "invalid"),
    ({"behavior_passed": True}, {"behavior_passed": True}, "invalid"),
    ({"behavior_passed": False}, {"behavior_passed": False}, "invalid"),
])
def test_calibration_needs_both_controls(gold, negative, status):
    from mewcode.evaluation.swebench import calibration_status

    assert calibration_status(gold, negative) == status


@pytest.mark.parametrize("gold_passed", [True, False])
def test_calibration_keeps_previous_snapshot(
    tmp_path, monkeypatch, gold_passed,
):
    import scripts.validate_swebench as validation

    root = tmp_path / "state"
    manifest = install(root / "datasets")
    case_id = manifest["cases"][0]["case_id"]
    previous = {
        "status": "invalid",
        "cases": {case_id: {
            "status": "invalid", "case_sha256": "previous-revision",
            "gold_resolved": None, "no_patch_resolved": None,
            "errors": {"gold": "previous infrastructure error"},
        }},
        "previous": {"status": "pending", "model_calls": 0},
    }
    status_path = root / "datasets/swebench-lite/verification.json"
    original = json.dumps(previous).encode("utf-8")
    status_path.write_bytes(original)
    archive = root / "checks/earlier/verification.json"
    archive.parent.mkdir(parents=True)
    archive.write_bytes(original)

    def grade(grading_path, patch, output, image_id, *, harness_image):
        passed = gold_passed if patch.name == "gold.patch" else False
        return {"behavior_passed": passed,
                "checks": [{"name": "local-check", "passed": passed}]}

    monkeypatch.setattr(validation, "grade_patch", grade)
    monkeypatch.setattr(validation.sys, "argv", [
        "validate_swebench.py", "--root", str(root),
    ])
    if gold_passed:
        validation.main()
    else:
        with pytest.raises(SystemExit, match="官方评分校验未通过"):
            validation.main()

    current = json.loads(status_path.read_text(encoding="utf-8"))
    assert current["cases"][case_id]["gold_resolved"] is gold_passed
    assert current["previous"] == previous
    assert archive.read_bytes() == original
    saved = Path(current["directory"]) / "verification.json"
    assert json.loads(saved.read_text(encoding="utf-8")) == current


async def test_official_solution_remains_separate_from_delivery_error(
    tmp_path, monkeypatch,
):
    import mewcode.evaluation.runner as runner
    from mewcode.evaluation.worker import run_batch

    root = tmp_path / "state"
    manifest = install(root / "datasets")
    (root / "datasets/swebench-lite/verification.json").write_text(json.dumps({
        "cases": {"psf__requests-1000": {
            "status": "passed", "case_sha256": manifest["cases"][0]["sha256"],
        }},
    }), encoding="utf-8")
    config = tmp_path / "config.yaml"
    config.write_text(
        "protocol: openai\nmodel: unused\n"
        "base_url: http://127.0.0.1:1\napi_key: unused\n", encoding="utf-8",
    )
    service = EvaluationService(root)
    batch = service.plan(BatchDraft(
        suite="swebench-lite", case_ids=["psf__requests-1000"],
        variants=[Variant(name="baseline")], mode="real",
        config_path=str(config),
    ))

    async def execute(*args, **kwargs):
        return {
            "completed": False, "accepted": True, "official_solved": True,
            "score": {"behavior_passed": True, "checks": []},
            "error": "delivery request interrupted", "provider_errors": 1,
            "acceptance_status": "passed", "usage": {"calls": 0},
        }

    monkeypatch.setattr(runner, "execute_case", execute)
    await run_batch(root, batch["batch_id"])
    run = service.batch(batch["batch_id"])["runs"][0]
    assert run["status"] == "interrupted"
    assert run["assessment"]["solved"] is True
    assert run["assessment"]["status"] == "passed"
    assert run["raw"]["error"] == "delivery request interrupted"


async def test_repository_case_uses_existing_loop_and_records_official_solution(
    tmp_path, monkeypatch,
):
    from dataclasses import replace

    from mewcode.config import Config
    from mewcode.evaluation.cases import load_cases
    from mewcode.evaluation.runner import execute_case
    from mewcode.evaluation.swebench_runtime import SWEbenchWorkspace
    from mewcode.providers.base import Done, Provider, TextDelta, ToolCallDone
    from scripts.skill_eval_cases import prepare_workspace

    install(tmp_path / "datasets")
    case = load_cases("swebench-lite", dataset_root=tmp_path / "datasets")[0]

    def prepare(self):
        return prepare_workspace(self.workspace, replace(
            case, suite="v1", files={"app.py": "value = 0\n"},
        ))

    monkeypatch.setattr(SWEbenchWorkspace, "prepare", prepare)
    monkeypatch.setattr(SWEbenchWorkspace, "close", lambda self: None)
    monkeypatch.setattr(SWEbenchWorkspace, "score", lambda self: {
        "behavior_passed": True,
        "checks": [{"name": "official-test", "passed": True}],
    })

    class LocalProvider(Provider):
        execution_kind = "local-scripted"
        calls = 0

        async def stream(self, messages, *, system=None, tools=None):
            self.calls += 1
            assert "SECRET_" not in repr(messages)
            assert "Linux" in repr(system)
            if self.calls == 1:
                yield ToolCallDone("edit", "write_file", {
                    "path": "app.py", "content": "value = 1\n",
                })
            else:
                yield TextDelta("已完成本地接线校验。")
            yield Done("completed", None)

    provider = LocalProvider()
    result = await execute_case(
        tmp_path / "run", case, "baseline", 1,
        lambda *args: provider,
        config=Config(protocol="openai", model="local", api_key="unused",
                      base_url="http://127.0.0.1:1"),
        max_calls=3, rates=None,
        grading_path=(tmp_path / "datasets/swebench-lite/grading"
                      / (case.case_id + ".json")),
    )
    assert result["accepted"] is True
    assert result["official_solved"] is True
    assert result["metrics"]["tool_calls"] == 1
    assert result["score"]["changed_files"] == ["app.py"]
    assert result["usage"]["calls"] == 2
    assert (tmp_path / "run/tools.jsonl").is_file()


@pytest.mark.parametrize(("report", "passed", "error"), [
    ({"psf__requests-1000": {"resolved": True,
       "tests_status": {"FAIL_TO_PASS": {"success": ["test_a"], "failure": []}}}},
     True, False),
    ({"psf__requests-1000": {"resolved": False,
       "tests_status": {"FAIL_TO_PASS": {"success": [], "failure": ["test_a"]}}}},
     False, False),
    ({}, None, True),
    ({"psf__requests-1000": {"resolved": "false"}}, None, True),
    ({"psf__requests-1000": {"resolved": False,
       "patch_successfully_applied": False, "infra_failure": False}}, None, True),
])
def test_official_score_distinguishes_unsolved_from_unavailable(
    report, passed, error,
):
    from mewcode.evaluation.swebench import official_score

    score = official_score(report, "psf__requests-1000")
    assert score["behavior_passed"] is passed
    assert bool(score.get("judge_error")) is error
    if passed is False:
        assert score["checks"][0]["passed"] is False
