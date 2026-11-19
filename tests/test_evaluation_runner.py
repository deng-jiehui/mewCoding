"""使用真实 AgentLoop 和本地 Provider 验证新旧入口与共享额度。"""

from pathlib import Path

from mewcode.evaluation.model import BatchDraft
from mewcode.evaluation.service import EvaluationService


async def test_new_runner_executes_two_groups_from_frozen_plan(tmp_path):
    service = EvaluationService(tmp_path / "state")
    batch = service.plan(
        BatchDraft(
            case_ids=["repair-alias"],
            max_total_calls=24,
        )
    )
    assert batch["status"] == "planned"
    assert service.store.calls(batch["batch_id"]) == 0
    from mewcode.evaluation.worker import run_batch

    await run_batch(service.store.root, batch["batch_id"])
    result = service.batch(batch["batch_id"])
    assert result["status"] == "completed"
    assert len(result["runs"]) == 2
    assert all(r["raw"]["accepted"] for r in result["runs"])
    assert all(r["assessment"]["solved"] for r in result["runs"])
    assert len({r["raw"]["workspace"] for r in result["runs"]}) == 2
    assert result["calls"] == sum(
        r["raw"]["usage"]["calls"] for r in result["runs"]
    )
    from mewcode.evaluation.artifacts import records

    directory = Path(result["runs"][0]["directory"])
    tools = list(records(directory / "tools.jsonl"))
    finished = [row for row in tools if row["phase"] == "finish"]
    assert finished and all(row["execution_id"] for row in finished)
    assert any(row["result"]["exit_code"] == 0 for row in finished)
    events = list(records(directory / "events.jsonl"))
    assert any(row["type"] == "TextBlock" for row in events)
    assert not any(row["type"] in {"TextOut", "ThinkOut"} for row in events)
    assert service.diff(result["runs"][0]["run_id"])
    assert (Path(batch["snapshot"]["root"]).parent / "report.md").is_file()
    assert any(
        "evidence" in ref
        for ref in service.learning_feedback(
            result["runs"][0]["run_id"],
        )["source_refs"]
    )


async def test_batch_request_limit_counts_all_groups(tmp_path):
    from mewcode.evaluation.worker import run_batch

    service = EvaluationService(tmp_path / "state")
    batch = service.plan(
        BatchDraft(case_ids=["repair-alias"], max_total_calls=7)
    )
    await run_batch(service.store.root, batch["batch_id"])
    result = service.batch(batch["batch_id"])
    assert result["calls"] == 7
    assert result["status"] == "interrupted"
    assert any(not r["raw"].get("accepted") for r in result["runs"])


def test_feedback_withholds_held_out_and_records_review(tmp_path):
    from tests.test_evaluation_import import archive

    service = EvaluationService(tmp_path / "state")
    batch = service.import_batch(archive(tmp_path))
    run_id = service.batch(batch["batch_id"])["runs"][0]["run_id"]
    assert service.learning_feedback(run_id)["availability"] == "withheld"
    service.set_learning_role(batch["batch_id"], "development")
    feedback = service.learning_feedback(run_id)
    assert feedback["availability"] == "available"
    assert feedback["source_refs"]
    service.set_learning_role(batch["batch_id"], "held_out")
    assert service.learning_feedback(run_id)["availability"] == "withheld"
