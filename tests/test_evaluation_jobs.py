"""并发额度、异常退出、停止和跨版本对照不应误报成功。"""

from concurrent.futures import ThreadPoolExecutor

import pytest

from mewcode.evaluation.model import BatchDraft
from mewcode.evaluation.service import EvaluationService


def test_budget_is_shared_under_concurrent_acquisition(tmp_path):
    service = EvaluationService(tmp_path / "state")
    batch = service.plan(
        BatchDraft(case_ids=["repair-alias"], max_total_calls=5)
    )
    batch["status"] = "running"
    service.store.update_batch(batch)
    run_id = service.store.runs(batch["batch_id"])[0]["run_id"]

    def request(call):
        try:
            service.store.acquire_request(run_id, call)
            return True
        except RuntimeError:
            return False

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(request, range(1, 16))) == 5
    assert service.store.calls(batch["batch_id"]) == 5


def test_recover_marks_active_run_and_keeps_partial_artifacts(tmp_path):
    service = EvaluationService(tmp_path / "state")
    batch = service.plan(BatchDraft(case_ids=["repair-alias"]))
    batch["status"] = "running"
    service.store.update_batch(batch)
    run = service.store.runs(batch["batch_id"])[0]
    run["status"] = "running"
    service.store.update_run(run)
    from pathlib import Path

    path = Path(run["directory"])
    path.mkdir(parents=True)
    (path / "events.jsonl").write_text('{"type":"RoundStart","n":1}\n')
    service.recover()
    detail = service.result(run["run_id"])
    assert detail["status"] == "interrupted"
    assert any(a["name"] == "events.jsonl" for a in detail["artifacts"])
    assert detail["assessment"] is None
    with pytest.raises(RuntimeError):
        service.store.acquire_request(run["run_id"], 1)


def test_comparison_rejects_missing_or_mismatched_evaluation_source(tmp_path):
    from tests.test_evaluation_import import archive

    service = EvaluationService(tmp_path / "state")
    batch = service.import_batch(archive(tmp_path))
    runs = service.store.runs(batch["batch_id"])
    result = service.compare(runs[0]["run_id"], runs[2]["run_id"])
    assert result["outcome"] == "incomparable"
    assert "case_revision" in result["reasons"]


def test_report_exports_preserve_unknown_and_history(tmp_path):
    from tests.test_evaluation_import import archive

    service = EvaluationService(tmp_path / "state")
    batch = service.import_batch(archive(tmp_path))
    markdown = service.export(batch["batch_id"], "md")
    csv = service.export(batch["batch_id"], "csv")
    assert "待复核" in markdown
    assert "pending_review" in csv
    assert "通过率" not in markdown


def test_real_plan_resolves_relative_config_before_worker_changes_directory(
    tmp_path,
    monkeypatch,
):
    config = tmp_path / "local.yaml"
    config.write_text(
        "protocol: openai\nmodel: local-test\n"
        "base_url: http://127.0.0.1:1\napi_key: local-only-test-key\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    service = EvaluationService(tmp_path / "state")
    batch = service.plan(
        BatchDraft(
            case_ids=["repair-alias"],
            mode="real",
            config_path="local.yaml",
            max_total_calls=0,
        )
    )
    assert batch["draft"]["config_path"] == str(config.resolve())
    assert "api_key" not in batch["config"]
