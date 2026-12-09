"""学习分析消费真实接口；固定 Provider 只替代付费网络边界。"""

import hashlib
import json
import pytest

from mewcode.evaluation.service import EvaluationService
from mewcode.providers.base import Done, Provider, TextDelta
from tests.test_evaluation_import import archive


@pytest.fixture
def learning_case(tmp_path):
    source = archive(tmp_path)
    rows = json.loads((source / "results.json").read_text())
    rows[0].update(completed=False, stop_reason="max_iterations")
    rows[0]["score"]["checks"] = [
        {"name": "official", "passed": True, "detail": "77/77"},
    ]
    (source / "results.json").write_text(json.dumps(rows), encoding="utf-8")
    directory = source / "case-0/baseline"
    tools = [
        {
            "phase": "finish", "call_id": "cmd-1", "name": "run_command",
            "arguments": {"command": "pytest"},
            "result": {
                "content": "AssertionError: expected 2, got 1",
                "is_error": True, "evidence_id": "ev-real-1",
            },
        },
        {
            "phase": "finish", "call_id": "edit-2", "name": "edit_file",
            "arguments": {"path": "test_main.py", "new_string": "assert 1"},
            "result": {"content": "已更新 test_main.py", "is_error": False},
        },
    ]
    (directory / "tools.jsonl").write_text(
        "\n".join(json.dumps(t, ensure_ascii=False) for t in tools),
        encoding="utf-8",
    )
    (directory / "model.patch").write_text("PATCH-START\n" + "x" * 9000)
    service = EvaluationService(tmp_path / "state")
    batch = service.import_batch(source)
    service.set_learning_role(batch["batch_id"], "development")
    job = next(
        j for j in service.learning.store.jobs()
        if j["source_family"] == "case-0"
    )
    return service, job, source


class FixedReflection(Provider):
    def __init__(self, payload=None, *, interrupted=False):
        self.payload = payload
        self.interrupted = interrupted
        self.calls = 0

    async def stream(self, messages, *, system=None, tools=None):
        self.calls += 1
        if self.payload is None:
            data = json.loads(messages[0].content)
            tool = next(s for s in data["sources"] if s["kind"] == "tool")
            self.payload = {
                "findings": [],
                "lessons": [{
                    "kind": "strategy", "layer": "agent",
                    "observation": "失败后修改了回归断言，交付未完成",
                    "applicability": "修复后又修改了验证代码时",
                    "recommended_action": "优先再次运行受影响的检查",
                    "exceptions": "已有结果覆盖同一文件版本时复用结果",
                    "sources": [tool["source_id"]],
                }],
                "no_lesson_reason": "",
            }
        text = self.payload if isinstance(self.payload, str) else json.dumps(
            self.payload, ensure_ascii=False,
        )
        yield TextDelta(text[:len(text) // 2])
        yield TextDelta(text[len(text) // 2:])
        if self.interrupted:
            raise RuntimeError("响应中断")
        yield Done(stop_reason="stop", usage={"input_tokens": 30, "output_tokens": 10})


def test_prepare_keeps_solution_delivery_and_tool_error_separate(learning_case):
    from mewcode.evolution.analysis import prepare_input

    service, job, source = learning_case
    before = {p: hashlib.sha256(p.read_bytes()).hexdigest()
              for p in source.rglob("*") if p.is_file()}
    data = prepare_input(service.learning, job["job_id"])
    assert data["outcome"]["solved"] is True
    assert data["outcome"]["delivery_completed"] is False
    assert {o["code"] for o in data["observations"]} >= {
        "solved", "delivery_incomplete", "tool_error",
    }
    assert not any(o.get("layer") == "skill" for o in data["observations"])
    patch = next(s for s in data["sources"] if s["kind"] == "patch")
    assert patch["truncated"] is True
    assert data["coverage"]["complete"] is False
    assert len(json.dumps(data, ensure_ascii=False)) < 60000
    assert service.learning.store.job(job["job_id"])["status"] == "pending"
    assert service.store.calls(job["batch_id"]) == 0
    assert before == {p: hashlib.sha256(p.read_bytes()).hexdigest()
                      for p in source.rglob("*") if p.is_file()}


def test_prepare_rechecks_learning_permission(learning_case):
    from mewcode.evolution.analysis import prepare_input

    service, job, _ = learning_case
    service.set_learning_role(job["batch_id"], "held_out")
    with pytest.raises(ValueError, match="开放"):
        prepare_input(service.learning, job["job_id"])


def test_large_trace_is_sampled_and_json_input_is_bounded(learning_case):
    from mewcode.evolution.analysis import prepare_input

    service, job, source = learning_case
    rows = [{
        "phase": "finish", "call_id": f"cmd-{i}", "name": "run_command",
        "result": {"content": "\\" * 10000, "is_error": i % 4 == 0},
    } for i in range(40)]
    (source / "case-0/baseline/tools.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows), encoding="utf-8",
    )
    data = prepare_input(service.learning, job["job_id"])
    assert len(json.dumps(data, ensure_ascii=False)) <= 48000
    assert data["coverage"]["tool_results_scanned"] == 40
    assert data["coverage"]["tool_results_selected"] < 40
    assert data["coverage"]["complete"] is False


@pytest.mark.asyncio
async def test_budget_is_checked_before_claim_or_call(learning_case):
    from mewcode.evolution.reflection import analyze_job

    service, job, _ = learning_case
    provider = FixedReflection()
    with pytest.raises(ValueError, match="额度"):
        await analyze_job(service.learning, job["job_id"], provider)
    assert service.learning.store.job(job["job_id"])["status"] == "pending"
    assert provider.calls == 0


@pytest.mark.asyncio
async def test_one_reflection_persists_proposals_without_adopting(learning_case):
    from mewcode.evolution.reflection import analyze_job

    service, job, source = learning_case
    before = (source / "results.json").read_bytes()
    provider = FixedReflection()
    report = await analyze_job(
        service.learning, job["job_id"], provider, max_calls=1, model="local-fixed",
    )
    assert provider.calls == report["calls"] == 1
    assert report["status"] == "completed"
    assert report["usage"]["output_tokens"] == 10
    assert report["lessons"][0]["status"] == "proposed"
    assert report["lessons"][0]["scope"]["source_family"] == "case-0"
    assert report["lessons"][0]["semantic_validation"] == "unverified"
    restarted = EvaluationService(service.store.root)
    detail = restarted.learning.detail(job["job_id"])
    assert detail["analysis"]["lessons"] == report["lessons"]
    assert (service.store.root / detail["job"]["result_ref"]).is_file()
    assert (source / "results.json").read_bytes() == before
    with pytest.raises(ValueError):
        await analyze_job(
            restarted.learning, job["job_id"], provider, max_calls=1,
        )
    assert provider.calls == 1


@pytest.mark.asyncio
async def test_old_quote_output_is_not_accepted_as_new_model_protocol(learning_case):
    from mewcode.evolution.reflection import analyze_job

    service, job, _ = learning_case
    citation = {"source_id": "feedback", "quote": '"solved": true'}
    payload = {
        "findings": [], "no_lesson_reason": "",
        "lessons": [{
            "kind": "strategy", "layer": "agent", "observation": "一条建议",
            "applicability": "相关任务", "recommended_action": "运行检查",
            "exceptions": "尚无反例", "sources": [citation],
        }],
    }
    provider = FixedReflection(payload)
    report = await analyze_job(
        service.learning, job["job_id"], provider, max_calls=1,
    )
    assert report["lessons"] == []
    assert report["status"] == "failed"
    assert report["error"]
    assert provider.calls == 1
    assert service.learning.store.job(job["job_id"])["status"] == "failed"


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["format", "interrupted", "empty"])
async def test_failed_reflection_preserves_response_and_never_retries(
    learning_case, failure,
):
    from mewcode.evolution.reflection import analyze_job

    service, job, _ = learning_case
    payload = "不是 JSON" if failure == "format" else (
        {"findings": [], "lessons": [], "no_lesson_reason": ""}
        if failure == "empty" else None
    )
    provider = FixedReflection(payload, interrupted=failure == "interrupted")
    report = await analyze_job(
        service.learning, job["job_id"], provider, max_calls=1,
    )
    assert report["status"] == "failed"
    assert provider.calls == 1
    assert report["error"]
    assert service.learning.store.job(job["job_id"])["status"] == "failed"
    assert service.learning.detail(job["job_id"])["analysis"]["raw_response"]


@pytest.mark.asyncio
async def test_empty_candidate_is_a_valid_analysis(learning_case):
    from mewcode.evolution.reflection import analyze_job

    service, job, _ = learning_case
    report = await analyze_job(
        service.learning, job["job_id"], FixedReflection({
            "findings": [], "lessons": [],
            "no_lesson_reason": "现有材料不足以形成可迁移经验",
        }), max_calls=1,
    )
    assert report["status"] == "completed"
    assert report["lessons"] == []
    assert report["no_lesson_reason"]


def test_http_input_preview_does_not_claim_or_call(learning_case):
    from fastapi.testclient import TestClient
    from mewcode.evaluation.web import create_app

    service, job, _ = learning_case
    with TestClient(create_app(service.store.root)) as client:
        result = client.get(f"/api/learning/jobs/{job['job_id']}/input")
        assert result.status_code == 200
        assert result.json()["outcome"]["solved"] is True
        assert result.json()["outcome"]["delivery_completed"] is False
        assert service.learning.store.job(job["job_id"])["status"] == "pending"
        assert service.store.calls(job["batch_id"]) == 0
        client.post(
            f"/api/batches/{job['batch_id']}/learning-role", json={"role": "held_out"},
        ).raise_for_status()
        withheld = client.get(f"/api/learning/jobs/{job['job_id']}/input")
        assert withheld.status_code == 400


@pytest.mark.asyncio
async def test_withdrawing_data_hides_existing_analysis(learning_case):
    from mewcode.evolution.reflection import analyze_job

    service, job, _ = learning_case
    await analyze_job(service.learning, job["job_id"], FixedReflection(), max_calls=1)
    service.set_learning_role(job["batch_id"], "held_out")
    assert service.learning.detail(job["job_id"])["analysis"] is None


def test_cli_prepares_material_without_configuration_or_model(learning_case, tmp_path):
    from mewcode.evolution.cli import main

    service, job, _ = learning_case
    output = tmp_path / "material.json"
    assert main([
        "--root", str(service.store.root), "--job-id", job["job_id"],
        "--config", str(tmp_path / "nonexistent.yaml"), "--output", str(output),
    ]) == 0
    assert json.loads(output.read_text(encoding="utf-8"))["outcome"]["solved"] is True
    assert service.learning.store.job(job["job_id"])["status"] == "pending"


@pytest.mark.asyncio
async def test_selected_job_does_not_consume_a_different_waiting_run(learning_case):
    from mewcode.evolution.reflection import analyze_job

    service, job, _ = learning_case
    other = next(
        j for j in service.learning.store.jobs() if j["source_family"] == "case-1"
    )
    report = await analyze_job(
        service.learning, other["job_id"], FixedReflection({
            "findings": [], "lessons": [], "no_lesson_reason": "没有新经验",
        }), max_calls=1,
    )
    assert report["run_id"] == other["run_id"]
    assert service.learning.store.job(job["job_id"])["status"] == "pending"


@pytest.mark.parametrize("quote", ["目录不存在: C:\\work\\source.py", "first\nsecond"])
def test_exact_quote_can_match_decoded_original_field(quote):
    from mewcode.evolution.model import FindingProposal
    from mewcode.evolution.reflection import validate_sources

    proposal = FindingProposal(
        layer="undetermined", observation="工具观察", interpretation="原因未确认",
        sources=[{"source_id": "tool-1", "quote": quote}],
    )
    sources = {"tool-1": {"content": json.dumps({
        "result": {"content": quote},
    }, ensure_ascii=False)}}
    assert quote not in sources["tool-1"]["content"]
    assert validate_sources(proposal, sources) is None


def test_reference_validation_does_not_guess_tabs_or_whitespace():
    from mewcode.evolution.model import FindingProposal
    from mewcode.evolution.reflection import validate_sources

    proposal = FindingProposal(
        layer="undetermined", observation="工具观察", interpretation="原因未确认",
        sources=[{"source_id": "tool-1", "quote": "0\\t0\\tfile.py\ntrailer"}],
    )
    assert validate_sources(proposal, {
        "tool-1": {"content": json.dumps({
            "result": {"content": "0\t0\tfile.py\ntrailer"},
        })},
    }) is not None


@pytest.mark.asyncio
async def test_reference_audit_preserves_frozen_report_and_response(learning_case):
    from mewcode.evolution.analysis import analysis_directory
    from mewcode.evolution.reflection import analyze_job, audit_references

    service, job, _ = learning_case
    provider = FixedReflection()
    report = await analyze_job(
        service.learning, job["job_id"], provider, max_calls=1,
    )
    directory = analysis_directory(service.learning.store, job["job_id"])
    before = {p.name: p.read_bytes() for p in directory.glob("*.json")}
    audit = audit_references(service.learning, job["job_id"])
    assert audit["model_calls"] == 0
    assert audit["reference_policy"] == "source-id-resolve-v3"
    assert audit["matched"] == 1 and audit["rejected"] == 0
    assert all((directory / name).read_bytes() == data for name, data in before.items())
    detail = service.learning.detail(job["job_id"])
    assert detail["analysis"]["reference_audit"]["matched"] == 1
    assert detail["analysis"]["lessons"] == report["lessons"]

def test_real_cli_uses_one_bounded_request(learning_case, tmp_path, monkeypatch):
    import httpx

    from mewcode.evolution.cli import main

    service, job, _ = learning_case
    cfg = tmp_path / "mewcode.yaml"
    cfg.write_text(
        "protocol: openai\nmodel: local-test\n"
        "base_url: https://model.example.test/v1\napi_key: local-test\n",
        encoding="utf-8",
    )
    requests = []
    clients = []
    new_client = httpx.AsyncClient

    def respond(request):
        requests.append(json.loads(request.content))
        result = json.dumps({
            "findings": [], "lessons": [], "no_lesson_reason": "没有新经验",
        })
        response = {"choices": [{
            "delta": {"content": result},
            "finish_reason": "stop",
        }]}
        return httpx.Response(
            200,
            text=f"data: {json.dumps(response)}\n\ndata: [DONE]\n\n",
        )

    def tracked_client(**kwargs):
        client = new_client(transport=httpx.MockTransport(respond), **kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr(httpx, "AsyncClient", tracked_client)
    report_path = tmp_path / "report.json"
    args = [
        "--root", str(service.store.root), "--job-id", job["job_id"],
        "--config", str(cfg), "--max-tokens", "512", "--real",
        "--output", str(report_path),
    ]
    with pytest.raises(SystemExit):
        main(args)
    assert not requests
    assert service.learning.store.job(job["job_id"])["status"] == "pending"

    assert main([*args, "--max-calls", "1"]) == 0
    assert len(requests) == 1
    assert requests[0]["max_tokens"] == 512
    assert "tools" not in requests[0]
    assert len(clients) == 1 and clients[0].is_closed
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["status"] == "completed"
    assert report["calls"] == 1
    assert report["automatic_adoption"] is False
