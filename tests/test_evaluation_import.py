"""评测基座：只读导入、三态与产物必须可以追溯。"""

import hashlib
import json

import pytest


def archive(tmp_path):
    root = tmp_path / "history"
    root.mkdir()
    rows = []
    for index, accepted in enumerate([True, False, None]):
        directory = root / f"case-{index}" / "baseline"
        directory.mkdir(parents=True)
        (directory / "answer.md").write_text("历史答复", encoding="utf-8")
        (directory / "requests.jsonl").write_text(
            json.dumps(
                {
                    "event": "request",
                    "call": 1,
                    "messages": [{"role": "user", "content": "修复"}],
                }
            )
            + "\n",
            encoding="utf-8",
        )
        rows.append(
            {
                "case_id": f"case-{index}",
                "group": "baseline",
                "repeat": 1,
                "accepted": accepted,
                "completed": True,
                "score": {"behavior_passed": accepted},
                "usage": {"calls": 1, "monetary_cost": None},
                "artifact_path": f"case-{index}/baseline",
                "split": "development",
                "case_sha256": f"hash-{index}",
            }
        )
    (root / "results.json").write_text(json.dumps(rows), encoding="utf-8")
    (root / "plan.json").write_text(
        json.dumps(
            {
                "model": "local",
                "diagnostic_policy": "dimensions",
            }
        ),
        encoding="utf-8",
    )
    (root / "review.json").write_text(
        json.dumps(
            {
                "rows": [
                    {
                        "case_id": "case-2",
                        "group": "baseline",
                        "mechanism_supported": True,
                        "review_note": "分项支持不代表总验收",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    return root


def test_import_keeps_verdicts_and_files_and_is_idempotent(tmp_path):
    from mewcode.evaluation.service import EvaluationService

    source = archive(tmp_path)
    before = {
        p: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in source.rglob("*")
        if p.is_file()
    }
    service = EvaluationService(tmp_path / "state")
    batch = service.import_batch(source)
    assert service.import_batch(source)["batch_id"] == batch["batch_id"]
    runs = service.batch(batch["batch_id"])["runs"]
    assert len(runs) == 3
    assert [run["raw"]["accepted"] for run in runs] == [True, False, None]
    assert [run["assessment"]["status"] for run in runs] == [
        "passed",
        "failed",
        "pending_review",
    ]
    assert service.result(runs[2]["run_id"])["review"]["mechanism_supported"]
    assert service.result(runs[2]["run_id"])["assessment"]["solved"] is None
    assert before == {
        p: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in source.rglob("*")
        if p.is_file()
    }


def test_review_adds_revision_without_rewriting_original(tmp_path):
    from mewcode.evaluation.service import EvaluationService

    service = EvaluationService(tmp_path / "state")
    batch = service.import_batch(archive(tmp_path))
    run = service.batch(batch["batch_id"])["runs"][2]
    service.assess(
        run["run_id"], solved=True, reviewer="用户", reason="已核对"
    )
    detail = service.result(run["run_id"])
    assert detail["assessment"]["revision"] == 2
    assert detail["assessment"]["solved"] is True
    assert detail["assessments"][0]["raw_accepted"] is None
    assert detail["raw"]["accepted"] is None


def test_artifact_is_registered_and_unknown_id_cannot_read_paths(tmp_path):
    from mewcode.evaluation.service import EvaluationService

    service = EvaluationService(tmp_path / "state")
    batch = service.import_batch(archive(tmp_path))
    run_id = service.batch(batch["batch_id"])["runs"][0]["run_id"]
    artifacts = service.result(run_id)["artifacts"]
    answer = next(row for row in artifacts if row["name"] == "answer.md")
    assert service.artifact(answer["artifact_id"])["content"] == "历史答复"
    with pytest.raises(KeyError):
        service.artifact("../../pyproject.toml")


def test_invalid_import_does_not_leave_half_batch(tmp_path):
    from mewcode.evaluation.service import EvaluationService

    source = archive(tmp_path)
    rows = json.loads((source / "results.json").read_text())
    rows.append({"accepted": True})
    (source / "results.json").write_text(json.dumps(rows))
    service = EvaluationService(tmp_path / "state")
    with pytest.raises((KeyError, ValueError)):
        service.import_batch(source)
    assert service.batches() == []


def test_artifact_pagination_keeps_chinese_characters_intact(tmp_path):
    from mewcode.evaluation.service import EvaluationService

    source = archive(tmp_path)
    service = EvaluationService(tmp_path / "state")
    batch = service.import_batch(source)
    run = service.batch(batch["batch_id"])["runs"][0]
    artifact = next(
        a
        for a in service.result(run["run_id"])["artifacts"]
        if a["name"] == "answer.md"
    )
    parts, offset = [], 0
    for _ in range(30):
        page = service.artifact(
            artifact["artifact_id"], offset=offset, limit=1
        )
        parts.append(page["content"])
        offset = page["next_offset"]
        if not page["truncated"]:
            break
    assert "".join(parts) == "历史答复"
