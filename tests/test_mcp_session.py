"""McpSession 测试：握手序列、版本协商、调用前置状态、错误传播。"""

import pytest

from mewcode.mcp.session import McpSession
from mewcode.mcp.transport import McpError, Transport


class ScriptedTransport(Transport):
    """脚本化传输：按顺序回录制的响应；记录全部发出的消息。"""

    def __init__(self, script):
        super().__init__()
        self.script = list(script)
        self.sent = []

    async def _send(self, msg):
        self.sent.append(msg)
        if "id" not in msg:
            return  # 通知无响应
        reply = self.script.pop(0)
        if isinstance(reply, Exception):
            raise reply
        self._dispatch({**reply, "jsonrpc": "2.0", "id": msg["id"]})

    async def aclose(self):
        self._closed = True


_OK_INIT = {"result": {"protocolVersion": "2024-11-05", "serverInfo": {"name": "s"}}}
_OK_LIST = {"result": {"tools": [{"name": "t1", "inputSchema": {"type": "object"}}]}}


async def _ready_session(script_extra=()) -> ScriptedTransport:
    t = ScriptedTransport([_OK_INIT] + list(script_extra))
    s = McpSession(t, "fake")
    await s.initialize()
    return t


class TestHandshake:
    async def test_sequence(self):
        t = await _ready_session()
        methods = [m["method"] for m in t.sent]
        assert methods == ["initialize", "notifications/initialized"]
        # initialize 带协议版本与 clientInfo；initialized 是通知（无 id）
        init, notif = t.sent
        assert init["params"]["clientInfo"]["name"] == "mewcode"
        assert "id" in init and "id" not in notif

    async def test_protocol_version_from_server(self):
        t = await _ready_session()
        s = McpSession(t, "fake")  # 已经在 _ready_session 里 initialize 过了
        # 直接验证：script 返回 2024-11-05 → session.protocol_version 应采用它
        t2 = ScriptedTransport([_OK_INIT])
        s2 = McpSession(t2, "fake")
        await s2.initialize()
        assert s2.protocol_version == "2024-11-05"
        assert s2.state == "ready"

    async def test_handshake_rpc_error(self):
        t = ScriptedTransport(
            [{"error": {"code": -32600, "message": "bad req"}}]
        )
        s = McpSession(t, "fake")
        with pytest.raises(McpError, match="bad req"):
            await s.initialize()
        assert s.state == "connecting"


class TestCalls:
    async def test_list_tools(self):
        t = await _ready_session([_OK_LIST])
        s = McpSession(t, "fake")
        s.state = "ready"
        tools = await s.list_tools()
        assert tools[0].name == "t1"

    async def test_call_tool(self):
        t = await _ready_session(
            [{"result": {"content": [{"type": "text", "text": "ok"}]}}]
        )
        s = McpSession(t, "fake")
        s.state = "ready"
        res = await s.call_tool("t1", {"a": 1})
        assert res["content"][0]["text"] == "ok"
        assert t.sent[-1]["method"] == "tools/call"
        assert t.sent[-1]["params"] == {"name": "t1", "arguments": {"a": 1}}

    async def test_not_ready_rejects(self):
        s = McpSession(ScriptedTransport([]), "fake")
        with pytest.raises(McpError, match="未就绪"):
            await s.call_tool("t1", {})

    async def test_closed_rejects(self):
        t = await _ready_session()
        s = McpSession(t, "fake")
        s.state = "ready"
        await s.aclose()
        with pytest.raises(McpError):
            await s.call_tool("t1", {})
