"""并发额度、重试与 HTTP 边界。"""

import asyncio
import json
import secrets
import threading

import httpx
import pytest

from .test_assistant import reply
from .test_service import A, B, C, auth, client, make_app


async def test_tenant_concurrency_does_not_block_other_tenants(tmp_path):
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow(request):
        if "wait" in str(request.content):
            entered.set()
            await release.wait()
        return reply("ok")

    async with client(make_app(tmp_path, slow, concurrent=1)) as c:
        job = asyncio.create_task(
            c.post("/v1/chat", headers=auth(), json={"message": "wait"})
        )
        await asyncio.wait_for(entered.wait(), 3)
        try:
            assert (
                await c.post(
                    "/v1/search", headers=auth(B), json={"queries": ["Python"]}
                )
            ).status_code == 429
            assert (
                await c.post("/v1/chat", headers=auth(C), json={"message": "go"})
            ).status_code == 200
        finally:
            release.set()
            await job


async def test_cancellation_while_reserving_does_not_consume_concurrency(
    tmp_path, monkeypatch
):
    from mewcode.web.store import Store

    started = threading.Event()
    proceed = threading.Event()
    original = Store.reserve

    def delayed(*args, **kwargs):
        ticket = original(*args, **kwargs)
        started.set()
        proceed.wait(4)
        return ticket

    monkeypatch.setattr(Store, "reserve", delayed)
    async with client(make_app(tmp_path, lambda r: reply("ok"), concurrent=1)) as c:
        task = asyncio.create_task(
            c.post("/v1/chat", headers=auth(), json={"message": "cancel"})
        )
        assert await asyncio.to_thread(started.wait, 3)
        task.cancel()
        proceed.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert (
            await c.post("/v1/chat", headers=auth(), json={"message": "again"})
        ).status_code == 200


async def test_request_idempotency_concurrent_and_across_instances(tmp_path):
    started, proceed = asyncio.Event(), asyncio.Event()

    async def delayed(request):
        started.set()
        await proceed.wait()
        return reply("one")

    group = secrets.token_hex(6)
    app = make_app(tmp_path, delayed, group=group)
    peer = make_app(tmp_path, delayed, group=group)
    data = {"message": "single", "request_id": "20000000-0000-4000-8000-000000000002"}
    async with client(app) as first, client(peer) as second:
        task = asyncio.create_task(first.post("/v1/chat", headers=auth(), json=data))
        await asyncio.wait_for(started.wait(), 2)
        try:
            other = await second.post("/v1/chat", headers=auth(), json=data)
            assert other.status_code == 409
        finally:
            proceed.set()
            result = await task
        assert result.json()["answer"] == "one"


async def test_chunked_input_limit_and_sse_upstream_failure(tmp_path):
    async def huge():
        for _ in range(10):
            yield b"x" * 1000000

    def broken(request):
        raise httpx.ConnectError("credential leak")

    async with client(make_app(tmp_path, broken)) as c:
        response = await c.post("/v1/chat", headers=auth(), content=huge())
        assert response.status_code == 413
        stream = await c.post(
            "/v1/chat/stream", headers=auth(), json={"message": "hello"}
        )
        end = json.loads(stream.text.strip().splitlines()[-1][5:])
        assert end["stage"] == "error" and end["status"] == 502
        assert "credential leak" not in stream.text


def test_credentials_and_endpoints_fail_closed():
    from mewcode.web.api import Settings

    key = {"token": A, "tenant": "t", "user": "u"}
    for options in (
        {"credentials": []},
        {"credentials": [key, key]},
        {"credentials": [{**key, "token": "too-short"}]},
        {"credentials": [key], "model_url": "http://external.example.com"},
    ):
        with pytest.raises(ValueError) as info:
            Settings(database_url="sqlite:///example.db", **options)
        assert A not in str(info.value)


async def test_openapi_describes_browser_contract_and_no_local_tools(tmp_path):
    app = make_app(tmp_path, lambda r: reply("ok"))
    async with client(app) as c:
        resp = await c.get("/openapi.json")
        doc = resp.json()
        assert "run_command" not in resp.text and A not in resp.text
        route = doc["paths"]["/v1/chat"]["post"]
        assert route.get("security") == [{"HTTPBearer": []}]
        assert route["responses"]["200"]["content"]["application/json"]["schema"]
        caps = (await c.get("/v1/capabilities", headers=auth())).json()
        assert caps["vision"] and caps["sources"] == ["tavily"] and caps["text"]
        assert "secret-key" not in str(caps)
