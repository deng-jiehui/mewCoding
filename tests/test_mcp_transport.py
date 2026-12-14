"""MCP transport 层测试：PendingMap / Stdio 真子进程 / HTTP MockTransport。"""

import asyncio
import json
import sys
from pathlib import Path

import httpx
import pytest

from mewcode.mcp.transport import (
    HttpTransport,
    McpError,
    PendingMap,
    StdioTransport,
)

pytestmark = pytest.mark.integration

FIXTURE = Path(__file__).parent / "fixtures" / "echo_mcp.py"


class TestPendingMap:
    async def test_new_and_resolve(self):
        pm = PendingMap()
        mid, fut = pm.new()
        assert mid == 1
        pm.resolve(mid, {"ok": True})
        assert await fut == {"ok": True}

    async def test_reject(self):
        pm = PendingMap()
        mid, fut = pm.new()
        pm.reject(mid, McpError("boom", -1))
        with pytest.raises(McpError):
            await fut

    async def test_fail_all(self):
        pm = PendingMap()
        _, f1 = pm.new()
        _, f2 = pm.new()
        pm.fail_all(McpError("closed"))
        for f in (f1, f2):
            with pytest.raises(McpError):
                await f


async def _stdio(**kw) -> StdioTransport:
    t = StdioTransport(sys.executable, [str(FIXTURE)], **kw)
    await t.start()
    return t


class TestStdioTransport:
    async def test_request_response_pairing(self):
        t = await _stdio()
        try:
            res = await t.request("initialize", {"x": 1})
            assert res["serverInfo"]["name"] == "echo-mcp"
            # 并发请求各自配对
            a, b = await asyncio.gather(
                t.request("tools/list"),
                t.request(
                    "tools/call",
                    {"name": "echo", "arguments": {"text": "hi"}},
                ),
            )
            assert a["tools"][0]["name"] == "echo"
            assert b["content"][0]["text"] == "hi"
        finally:
            await t.aclose()

    async def test_notify_no_hang(self):
        t = await _stdio()
        try:
            await t.notify("notifications/initialized")  # 无响应，不挂
        finally:
            await t.aclose()

    async def test_rpc_error_response(self):
        t = await _stdio()
        try:
            with pytest.raises(McpError) as ei:
                await t.request(
                    "tools/call", {"name": "ghost", "arguments": {}}
                )
            assert ei.value.code == -32602
        finally:
            await t.aclose()

    async def test_stderr_drained_to_buffer(self):
        t = await _stdio(env={"ECHO_MCP_STDERR": "1"})
        try:
            await t.request("initialize")
            for _ in range(50):  # 等 stderr reader 排水
                if t.stderr_tail():
                    break
                await asyncio.sleep(0.02)
            assert "echo-mcp starting up" in t.stderr_tail(1)[0]
        finally:
            await t.aclose()

    async def test_child_death_fails_pending(self):
        # 子进程立即退出：EOF → pending 兜底异常而非悬挂
        t = StdioTransport(sys.executable, ["-c", "pass"])
        await t.start()
        with pytest.raises(McpError, match="退出"):
            await t.request("initialize")
        await t.aclose()

    async def test_inbound_request_gets_32601(self):
        """dispatch 收到带 id+method 的 server 请求 → 回错误。"""
        t = await _stdio()
        sent = []

        async def capture(msg):
            sent.append(msg)

        t._send = capture  # type: ignore[assignment]
        t._dispatch({"jsonrpc": "2.0", "id": 99, "method": "sampling/x"})
        await asyncio.sleep(0.05)  # ensure_future 调度窗口
        assert sent and sent[0]["error"]["code"] == -32601
        await t.aclose()


def _http_client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


class TestHttpTransport:
    async def test_json_response(self):
        async def handler(req: httpx.Request) -> httpx.Response:
            body = json.loads(req.content)
            assert req.headers["Accept"].startswith("application/json")
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {"protocolVersion": "2025-03-26"},
                },
            )

        t = HttpTransport(
            "http://x/mcp", client=_http_client(handler)
        )
        res = await t.request("initialize")
        assert res["protocolVersion"] == "2025-03-26"
        await t.aclose()

    async def test_sse_response(self):
        async def handler(req: httpx.Request) -> httpx.Response:
            body = json.loads(req.content)
            payload = json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {"tools": [{"name": "t1"}]},
                }
            )
            return httpx.Response(
                200,
                content=f"event: message\ndata: {payload}\n\n".encode(),
                headers={"content-type": "text/event-stream"},
            )

        t = HttpTransport(
            "http://x/mcp", client=_http_client(handler)
        )
        res = await t.request("tools/list")
        assert res["tools"][0]["name"] == "t1"
        await t.aclose()

    async def test_session_id_carried(self):
        seen = []

        async def handler(req: httpx.Request) -> httpx.Response:
            seen.append(req.headers.get("mcp-session-id"))
            body = json.loads(req.content)
            headers = {}
            if body["method"] == "initialize":
                headers["mcp-session-id"] = "sess-42"
            return httpx.Response(
                200,
                json={"jsonrpc": "2.0", "id": body["id"], "result": {}},
                headers=headers,
            )

        t = HttpTransport(
            "http://x/mcp", client=_http_client(handler)
        )
        await t.request("initialize")
        await t.request("tools/list")
        assert seen == [None, "sess-42"]
        await t.aclose()

    async def test_notification_202(self):
        async def handler(req: httpx.Request) -> httpx.Response:
            return httpx.Response(202)

        t = HttpTransport(
            "http://x/mcp", client=_http_client(handler)
        )
        await t.notify("notifications/initialized")  # 202 不解析响应体

    async def test_http_error_raises(self):
        async def handler(req: httpx.Request) -> httpx.Response:
            return httpx.Response(500, text="boom")

        t = HttpTransport(
            "http://x/mcp", client=_http_client(handler)
        )
        with pytest.raises(httpx.HTTPStatusError):
            await t.request("initialize")
        await t.aclose()


async def test_mcp_close_joins_readers_and_resolves_pending():
    transport = await _stdio()
    readers = tuple(transport._tasks)
    _, pending = transport.pending.new()
    await transport.aclose()
    assert len(readers) == 2 and all(reader.done() for reader in readers)
    assert transport._proc.returncode is not None
    with pytest.raises(McpError):
        await pending
    await transport.aclose()


async def test_cancel_request_preserves_session_readers():
    transport = await _stdio()
    started = asyncio.Event()
    send = transport._send

    async def stalled(msg):
        started.set()
        await asyncio.Future()

    try:
        transport._send = stalled
        request = asyncio.create_task(transport.request("initialize"))
        await started.wait()
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        assert not transport.pending._pending and all(not t.done() for t in transport._tasks)
        transport._send = send
        assert (await transport.request("initialize"))["serverInfo"]["name"] == "echo-mcp"
    finally:
        await transport.aclose()
