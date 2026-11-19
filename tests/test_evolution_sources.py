"""材料应保留连续动作，引用只选择本次输入中的真实来源。"""

import json

import pytest

from mewcode.evaluation.service import EvaluationService
from mewcode.providers.base import Done, Provider, TextDelta
from tests.test_evolution_analysis import learning_case  # noqa: F401


class SelectingProvider(Provider):
    def __init__(self, source_ids=None):
        self.source_ids = source_ids
        self.calls = 0

    async def stream(self, messages, *, system=None, tools=None):
        self.calls += 1
        data = json.loads(messages[0].content)
        tool = next(s for s in data["sources"] if s["kind"] == "tool")
        self.input = data
        payload = {
            "findings": [], "no_lesson_reason": "",
            "lessons": [{
                "kind": "strategy", "layer": "agent",
                "observation": "检查失败后修改了文件，最终交付未完成",
                "applicability": "本项目检查失败后继续修改文件时",
                "recommended_action": "优先执行受影响的检查再决定是否扩大调查",
                "exceptions": "当前版本已有对应检查结果时可以复用",
                "sources": self.source_ids or [tool["source_id"]],
            }],
        }
        yield TextDelta(json.dumps(payload, ensure_ascii=False))
        yield Done(stop_reason="stop", usage={"input_tokens": 10})


def test_middle_failure_change_and_followup_are_kept_together(learning_case):
    from mewcode.evolution.analysis import prepare_input

    service, job, source = learning_case
    rows = [{
        "phase": "finish", "call_id": f"read-{i}", "name": "read_file",
        "arguments": {"path": f"file-{i}.py"},
        "result": {"content": f"source-{i}", "is_error": False},
    } for i in range(36)]
    rows[5].update(name="run_command", result={
        "content": "断言失败", "is_error": False, "exit_code": 1,
    })
    rows[7].update(name="edit_file", arguments={"path": "main.py"})
    rows[9].update(name="run_command", result={
        "content": "12 passed", "is_error": False, "exit_code": 0,
    })
    path = source / "case-0/baseline/tools.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    data = prepare_input(service.learning, job["job_id"])
    ids = {s["source_id"] for s in data["sources"]}
    assert {"tool-5", "tool-6", "tool-7", "tool-8", "tool-9"} <= ids
    assert data["schema_version"] == "learning-input-v2"
    assert data["coverage"]["complete"] is False
    assert data["coverage"]["omitted_tool_results"] > 0
    windows = data["coverage"]["windows"]
    assert any(
        {"tool-5", "tool-7", "tool-9"} <= set(w["source_ids"])
        for w in windows
    )


def test_tool_content_is_readable_without_json_escape_reconstruction(
    learning_case,
):
    from mewcode.evolution.analysis import prepare_input

    service, job, source = learning_case
    raw = "路径 C:\\project\\main.py\n0\t0\tmain.py\n下一行"
    path = source / "case-0/baseline/tools.jsonl"
    path.write_text(json.dumps({
        "phase": "finish", "name": "run_command", "call_id": "cmd-1",
        "arguments": {"command": "git diff --numstat"},
        "result": {"content": raw, "is_error": False, "exit_code": 0},
    }), encoding="utf-8")
    data = prepare_input(service.learning, job["job_id"])
    tool = next(s for s in data["sources"] if s["kind"] == "tool")
    assert raw in tool["content"]
    assert "git diff --numstat" in tool["content"]
    assert tool["locator"]["call_id"] == "cmd-1"


@pytest.mark.asyncio
async def test_model_selects_ids_and_program_attaches_exact_frozen_text(
    learning_case,
):
    from mewcode.evolution.reflection import analyze_job

    service, job, _ = learning_case
    provider = SelectingProvider()
    report = await analyze_job(
        service.learning, job["job_id"], provider, max_calls=1,
    )
    assert report["status"] == "completed"
    assert report["schema_version"] == "learning-analysis-v2"
    assert report["reference_policy"] == "source-id-resolve-v3"
    assert len(report["lessons"]) == 1
    citation = report["lessons"][0]["sources"][0]
    tool = next(s for s in provider.input["sources"] if s["kind"] == "tool")
    assert citation["quote"] == tool["content"]
    assert citation["locator"] == tool["locator"]
    assert citation["truncated"] == tool["truncated"]
    assert report["lessons"][0]["semantic_validation"] == "unverified"
    assert report["lessons"][0]["status"] == "proposed"
    assert provider.calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("ids", [["missing-id"], ["feedback", "missing-id"]])
async def test_unknown_source_rejects_whole_proposal_without_retry(
    learning_case, ids,
):
    from mewcode.evolution.reflection import analyze_job

    service, job, _ = learning_case
    provider = SelectingProvider(ids)
    report = await analyze_job(
        service.learning, job["job_id"], provider, max_calls=1,
    )
    assert report["status"] == "completed"
    assert report["lessons"] == []
    assert report["rejected"][0]["reason"]
    assert report["rejected"][0]["proposal"]["sources"] == ids
    assert provider.calls == 1


@pytest.mark.asyncio
async def test_reference_audit_understands_resolved_source_protocol(
    learning_case,
):
    from mewcode.evolution.reflection import analyze_job, audit_references

    service, job, _ = learning_case
    await analyze_job(
        service.learning, job["job_id"], SelectingProvider(), max_calls=1,
    )
    audit = audit_references(service.learning, job["job_id"])
    assert audit["reference_policy"] == "source-id-resolve-v3"
    assert audit["matched"] == 1 and audit["rejected"] == 0


def test_legacy_report_and_quote_still_load_without_rewriting(learning_case):
    from mewcode.evolution.analysis import analysis_directory
    from mewcode.evolution.reflection import audit_references

    service, job, _ = learning_case
    directory = analysis_directory(service.learning.store, job["job_id"])
    directory.mkdir(parents=True)
    payload = {"findings": [], "no_lesson_reason": "", "lessons": [{
        "kind": "strategy", "layer": "agent", "observation": "历史观察",
        "applicability": "历史条件", "recommended_action": "历史建议",
        "exceptions": "历史例外",
        "sources": [{"source_id": "old-tool", "quote": "C:\\old\\file.py"}],
    }]}
    input_data = {"sources": [{
        "source_id": "old-tool", "content": json.dumps({
            "result": {"content": "C:\\old\\file.py"},
        }),
    }]}
    report = {
        "schema_version": "learning-analysis-v1", "status": "completed",
        "reference_policy": "exact-json-values-v2", "rejected": [],
        "lessons": payload["lessons"],
    }
    for name, value in [
        ("report.json", report), ("input.json", input_data),
        ("response.json", {"text": json.dumps(payload)}),
    ]:
        (directory / name).write_text(json.dumps(value), encoding="utf-8")
    before = {p.name: p.read_bytes() for p in directory.glob("*.json")}
    restarted = EvaluationService(service.store.root)
    detail = restarted.learning.detail(job["job_id"])
    assert detail["analysis"]["lessons"] == payload["lessons"]
    audit = audit_references(service.learning, job["job_id"])
    assert audit["reference_policy"] == "exact-json-values-v2"
    assert audit["matched"] == 1
    assert all((directory / name).read_bytes() == value
               for name, value in before.items())
