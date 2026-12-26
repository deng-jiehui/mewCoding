"""跨租户、同租户不同用户、对话历史、限流和幂等性。"""

import asyncio
import json
import os
import secrets

import httpx
import pytest

from .test_assistant import hit, photo, reply

A, B, C = (secrets.token_urlsafe(32) for _ in range(3))


def auth(key=A):
    return {"Authorization": "Bearer " + key}


def make_app(tmp_path, upstream, *, limit=50, concurrent=4, group=None):
    from mewcode.web.api import Settings, create_app

    group = group or secrets.token_hex(6)
    db = os.environ.get("MEW_TEST_DATABASE_URL") or f"sqlite:///{tmp_path / 'chat.db'}"
    config = Settings(
        database_url=db,
        model_url="https://llm.test/v1",
        text_model="text",
        vision_model="vision",
        api_key="secret-key",
        tavily="key",
        rpm=limit,
        concurrency=concurrent,
        credentials=[
            {"token": A, "tenant": group, "user": "alice"},
            {"token": B, "tenant": group, "user": "bob"},
            {"token": C, "tenant": group + "-2", "user": "alice"},
        ],
    )
    return create_app(config, transport=httpx.MockTransport(upstream))


def client(app):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", timeout=10
    )


async def test_auth_before_any_mutation_and_scope_from_credentials(tmp_path):
    app = make_app(tmp_path, lambda request: reply("ok"))
    async with client(app) as c:
        for headers in ({}, auth("wrong"), {"X-Tenant": "xyz", "X-User": "alice"}):
            assert (
                await c.get("/v1/conversations", headers=headers)
            ).status_code == 401
        assert (await c.get("/healthz")).status_code == 200
        invalid = await c.post(
            "/v1/chat", headers=auth(), json={"tenant": "abc", "message": "secret-text"}
        )
        assert invalid.status_code == 422 and "secret-text" not in invalid.text
        result = await c.post("/v1/chat", headers=auth(), json={"message": "私有内容"})
        assert result.status_code == 200, result.text
        ident = result.json()["conversation_id"]
        url = f"/v1/conversations/{ident}"
        for key in (B, C):
            assert (await c.get(url, headers=auth(key))).status_code == 404
            assert (await c.delete(url, headers=auth(key))).status_code == 404
            cross = await c.post(
                "/v1/chat",
                headers=auth(key),
                json={"message": "读历史", "conversation_id": ident},
            )
            assert cross.status_code == 404
            assert not (await c.get("/v1/conversations", headers=auth(key))).json()
        history = (await c.get(url, headers=auth())).json()
        assert history[0]["message"] == "私有内容" and history[0]["answer"] == "ok"
        assert (await c.delete(url, headers=auth())).status_code == 204
        assert (await c.get(url, headers=auth())).status_code == 404


async def test_history_learning_isolation_temporary_and_deletion(tmp_path):
    calls = []

    def respond(request):
        calls.append(json.loads(request.content)["messages"])
        return reply("已收到")

    async with client(make_app(tmp_path, respond)) as c:
        result = await c.post(
            "/v1/chat", headers=auth(), json={"message": "以后回答简洁"}
        )
        ident = result.json()["conversation_id"]
        await c.post(
            "/v1/chat",
            headers=auth(),
            json={"message": "下一轮", "conversation_id": ident},
        )
        assert "简洁" in calls[-1][0]["content"]
        assert calls[-1][-3]["content"] == "以后回答简洁"
        await c.post("/v1/chat", headers=auth(C), json={"message": "你好"})
        assert "简洁" not in str(calls[-1])
        temporary = await c.post(
            "/v1/chat",
            headers=auth(),
            json={"message": "以后回答详细", "temporary": True},
        )
        assert temporary.json()["conversation_id"] is None and "简洁" not in str(
            calls[-1]
        )
        assert len((await c.get("/v1/conversations", headers=auth())).json()) == 1
        assert "简洁" in (await c.get("/v1/preferences", headers=auth())).text
        assert "简洁" not in (await c.get("/v1/preferences", headers=auth(B))).text
        assert (await c.delete("/v1/preferences", headers=auth())).status_code == 204
        assert "简洁" not in (await c.get("/v1/preferences", headers=auth())).text


async def test_exact_retry_is_idempotent_payload_conflict_and_quota(tmp_path):
    calls = []

    def respond(request):
        calls.append(1)
        return reply("ok")

    async with client(make_app(tmp_path, respond, limit=2)) as c:
        data = {"message": "一", "request_id": "10000000-0000-4000-8000-000000000001"}
        first = await c.post("/v1/chat", headers=auth(), json=data)
        second = await c.post("/v1/chat", headers=auth(), json=data)
        assert (
            first.status_code == 200
            and first.json() == second.json()
            and len(calls) == 1
        )
        conflict = await c.post(
            "/v1/chat", headers=auth(), json={**data, "message": "二"}
        )
        assert conflict.status_code == 409
        assert (await c.post("/v1/chat", headers=auth(B), json=data)).status_code == 200
        assert (
            await c.post("/v1/chat", headers=auth(), json={"message": "三"})
        ).status_code == 429
        assert (await c.post("/v1/chat", headers=auth(C), json=data)).status_code == 200


async def test_leases_serialize_same_conversation_and_release_on_cancel(tmp_path):
    entered = asyncio.Event()

    async def wait(request):
        if entered.is_set():
            return reply("ok")
        if "wait" in str(request.content):
            entered.set()
            await asyncio.Future()
        return reply("ok")

    async with client(make_app(tmp_path, wait)) as c:
        first = await c.post("/v1/chat", headers=auth(), json={"message": "init"})
        ident = first.json()["conversation_id"]
        data = {"message": "wait", "conversation_id": ident}
        job = asyncio.create_task(c.post("/v1/chat", headers=auth(), json=data))
        await asyncio.wait_for(entered.wait(), 3)
        try:
            assert (
                await c.post("/v1/chat", headers=auth(), json=data)
            ).status_code == 409
            assert (
                await c.delete(f"/v1/conversations/{ident}", headers=auth())
            ).status_code == 409
        finally:
            job.cancel()
            with pytest.raises(asyncio.CancelledError):
                await job
        assert (await c.post("/v1/chat", headers=auth(), json=data)).status_code == 200


async def test_bound_request_and_history_does_not_persist_image(tmp_path):
    async with client(make_app(tmp_path, lambda request: reply("蓝色"))) as c:
        oversized = await c.post("/v1/chat", headers=auth(), content=b"x" * 9_100_000)
        assert oversized.status_code == 413
        invalid = await c.post(
            "/v1/chat", headers=auth(), json={"images": ["data:image/png;base64,xxx"]}
        )
        assert invalid.status_code == 422 and "xxx" not in invalid.text
        img = photo()
        resp = await c.post("/v1/chat", headers=auth(), json={"images": [img]})
        ident = resp.json()["conversation_id"]
        history = await c.get(f"/v1/conversations/{ident}", headers=auth())
        assert history.json()[0]["image_count"] == 1 and "蓝色" in history.text
        assert img not in history.text and "base64" not in history.text


async def test_search_endpoint_and_sse_citations(tmp_path):
    def handler(request):
        if request.url.host != "llm.test":
            return hit()
        if json.loads(request.content)["messages"][-1]["role"] == "tool":
            return reply("支持 [S1]")
        return reply(None, call={"queries": ["FastAPI"]})

    async with client(make_app(tmp_path, handler)) as c:
        report = await c.post(
            "/v1/search", headers=auth(), json={"queries": ["FastAPI"]}
        )
        assert report.json()["sources"][0]["url"] == "https://docs.example.org/FastAPI"
        res = await c.post(
            "/v1/chat/stream",
            headers=auth(),
            json={"message": "FastAPI", "search": "required"},
        )
        assert res.headers["content-type"].startswith("text/event-stream")
        events = [
            json.loads(s[5:]) for s in res.text.splitlines() if s.startswith("data:")
        ]
        assert "evidence" in [e["stage"] for e in events]
        assert events[-1]["stage"] == "done"
        assert events[-1]["data"]["citations"][0]["id"] == "S1"


async def test_errors_are_sanitized_and_never_persist_partial_state(tmp_path):
    def fail(request):
        return httpx.Response(401, text="secret-key upstream body")

    async with client(make_app(tmp_path, fail)) as c:
        resp = await c.post(
            "/v1/chat", headers=auth(), json={"message": "以后回答详细"}
        )
        assert resp.status_code == 502 and "secret" not in resp.text
        assert not (await c.get("/v1/conversations", headers=auth())).json()
        assert "详细" not in (await c.get("/v1/preferences", headers=auth())).text
