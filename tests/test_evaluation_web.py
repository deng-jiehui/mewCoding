"""本地 HTTP 入口必须展示原始材料，并保持评价和学习范围。"""

import json

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from tests.test_evaluation_import import archive


def test_http_reads_complete_call_and_keeps_pending_review(tmp_path):
    from mewcode.evaluation.web import create_app

    source = archive(tmp_path)
    requests = source / "case-2/baseline/requests.jsonl"
    with requests.open("a", encoding="utf-8") as stream:
        for text in ["你", "好"]:
            stream.write(
                json.dumps(
                    {
                        "event": "response",
                        "call": 1,
                        "value": {"type": "TextDelta", "text": text},
                    }
                )
                + "\n"
            )
        stream.write(
            json.dumps({"event": "end", "call": 1, "done": True}) + "\n"
        )
    with TestClient(create_app(tmp_path / "state")) as client:
        response = client.post("/api/imports", json={"path": str(source)})
        assert response.status_code == 200
        batch = client.get(
            "/api/batches/" + response.json()["batch_id"]
        ).json()
        run = batch["runs"][2]
        detail = client.get("/api/runs/" + run["run_id"]).json()
        assert detail["assessment"]["status"] == "pending_review"
        call = client.get(f"/api/runs/{run['run_id']}/calls/1").json()
        assert call["request"]["messages"][0]["content"] == "修复"
        assert call["responses"][0]["value"]["text"] == "你好"
        feedback = client.get(
            f"/api/runs/{run['run_id']}/learning-feedback"
        ).json()
        assert feedback["availability"] == "withheld"
        assert client.get("/api/artifacts/not-registered").status_code == 404
        assert client.get("/").status_code == 200


def test_unknown_config_cannot_silently_start_remote_requests(tmp_path):
    from mewcode.evaluation.web import create_app

    with TestClient(create_app(tmp_path / "state")) as client:
        response = client.post(
            "/api/batches/plan",
            json={
                "case_ids": ["repair-alias"],
                "mode": "real",
            },
        )
        assert response.status_code == 422
        response = client.post(
            "/api/batches/plan",
            json={
                "case_ids": ["repair-alias"],
                "max_total_calls": 0,
            },
        )
        assert response.status_code == 200
        batch_id = response.json()["batch_id"]
        client.post(f"/api/batches/{batch_id}/start").raise_for_status()
        batch = client.get(f"/api/batches/{batch_id}").json()
        assert batch["status"] == "interrupted"
        assert batch["calls"] == 0
        assert all(r["status"] == "interrupted" for r in batch["runs"])


def test_legacy_events_are_coalesced_and_tools_remain_linked(tmp_path):
    from mewcode.evaluation.web import create_app

    source = archive(tmp_path)
    events = source / "case-0/baseline/events.jsonl"
    rows = [
        {"type": "TextOut", "text": "先"},
        {"type": "TextOut", "text": "检查"},
        {
            "type": "ToolCallStart",
            "id": "read-1",
            "name": "read_file",
            "input": {"path": "main.py"},
        },
        {
            "type": "ToolCallEnd",
            "id": "read-1",
            "name": "read_file",
            "result": {"content": "源码", "is_error": False},
        },
    ]
    events.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    with TestClient(create_app(tmp_path / "state")) as client:
        batch_id = client.post(
            "/api/imports", json={"path": str(source)}
        ).json()["batch_id"]
        run = client.get("/api/batches/" + batch_id).json()["runs"][0]
        timeline = client.get(
            f"/api/runs/{run['run_id']}/timeline?stream=events"
        ).json()
        assert timeline["rows"][0]["data"]["type"] == "TextBlock"
        assert timeline["rows"][0]["data"]["text"] == "先检查"
        tools = client.get(
            f"/api/runs/{run['run_id']}/timeline?stream=tools"
        ).json()
        assert tools["rows"][1]["data"]["call_id"] == "read-1"
        assert tools["rows"][1]["data"]["result"]["content"] == "源码"
