"""MCP 配置两层合并 + Manager 生命周期测试。"""

import pytest

from mewcode.mcp import connect_all, load_mcp_servers
from mewcode.mcp.session import McpToolInfo
from mewcode.mcp.transport import McpError, Transport
from mewcode.tools.registry import ToolRegistry


def _write(path, text):
    path.write_text(text, encoding="utf-8")
    return path


class TestMerge:
    def test_project_overrides_user(self, tmp_path):
        user = _write(
            tmp_path / "user.yaml",
            "mcp_servers:\n  fs:\n    command: user_cmd\n    args: [a]\n",
        )
        proj = _write(
            tmp_path / "proj.yaml",
            "mcp_servers:\n  fs:\n    command: proj_cmd\n",
        )
        servers, _ = load_mcp_servers(proj, user)
        assert servers["fs"].command == "proj_cmd"
        assert servers["fs"].args == ()  # 整条覆盖，不做字段级 merge

    def test_user_only(self, tmp_path):
        user = _write(
            tmp_path / "user.yaml",
            "mcp_servers:\n  a:\n    url: http://x/mcp\n",
        )
        servers, _ = load_mcp_servers(tmp_path / "none.yaml", user)
        assert servers["a"].type == "http"

    def test_no_config_empty(self, tmp_path):
        servers, warns = load_mcp_servers(
            tmp_path / "n1.yaml", tmp_path / "n2.yaml"
        )
        assert servers == {} and warns == []

    def test_bad_yaml_tolerated(self, tmp_path):
        proj = _write(tmp_path / "p.yaml", "mcp_servers: [bad")
        servers, warns = load_mcp_servers(proj, None)
        assert servers == {} and warns


class TestParse:
    def test_type_inference(self, tmp_path):
        f = _write(
            tmp_path / "p.yaml",
            "mcp_servers:\n"
            "  s1:\n    command: npx\n"
            "  s2:\n    url: http://x/\n"
            "  s3:\n    type: stdio\n    command: c\n"
            "  s4:\n    name: 无效\n",
        )
        servers, warns = load_mcp_servers(f, None)
        assert servers["s1"].type == "stdio"
        assert servers["s2"].type == "http"
        assert servers["s3"].type == "stdio"
        assert "s4" not in servers and any("s4" in w for w in warns)

    def test_env_expand(self, tmp_path, monkeypatch):
        monkeypatch.setenv("MY_KEY", "secret")
        f = _write(
            tmp_path / "p.yaml",
            "mcp_servers:\n  s:\n    url: http://x/\n"
            "    headers: {Auth: 'Bearer ${MY_KEY}', Miss: '${NOPE}'}\n",
        )
        servers, warns = load_mcp_servers(f, None)
        assert servers["s"].headers["Auth"] == "Bearer secret"
        assert servers["s"].headers["Miss"] == ""
        assert any("NOPE" in w for w in warns)

    def test_stdio_missing_command_skipped(self, tmp_path):
        f = _write(
            tmp_path / "p.yaml",
            "mcp_servers:\n  s:\n    type: stdio\n",
        )
        servers, warns = load_mcp_servers(f, None)
        assert servers == {} and any("command" in w for w in warns)

    def test_timeout_config(self, tmp_path):
        f = _write(
            tmp_path / "p.yaml",
            "mcp_servers:\n  s:\n    url: http://x/\n    timeout: 120\n",
        )
        servers, _ = load_mcp_servers(f, None)
        assert servers["s"].timeout == 120.0


class _FakeTransport(Transport):
    """connect_all 测试用：可控握手/列表结果。"""

    next_error = None  # 类级开关：下一个实例化握手抛错

    async def _send(self, msg):
        if "id" not in msg:
            return
        method = msg["method"]
        if method == "initialize":
            if _FakeTransport.next_error:
                err = _FakeTransport.next_error
                _FakeTransport.next_error = None
                raise err
            self._dispatch(
                {
                    "jsonrpc": "2.0",
                    "id": msg["id"],
                    "result": {"protocolVersion": "2025-03-26"},
                }
            )
        elif method == "tools/list":
            self._dispatch(
                {
                    "jsonrpc": "2.0",
                    "id": msg["id"],
                    "result": {
                        "tools": [
                            {"name": "t1", "inputSchema": {"type": "object"}}
                        ]
                    },
                }
            )

    async def aclose(self):
        self._closed = True


class TestConnectAll:
    async def test_registers_tools(self, tmp_path):
        from mewcode.mcp.config import ServerConfig

        reg = ToolRegistry()
        m = await connect_all(
            {"srv": ServerConfig("srv", "stdio", command="x")},
            reg,
            transport_factory=lambda c: _FakeTransport(),
        )
        assert "srv" in m.handles
        assert reg.get("mcp__srv__t1") is not None
        await m.aclose()

    async def test_failure_isolated(self, tmp_path):
        from mewcode.mcp.config import ServerConfig

        calls = []

        def factory(cfg):
            t = _FakeTransport()
            if cfg.name == "bad":
                _FakeTransport.next_error = McpError("握手失败")
            calls.append(cfg.name)
            return t

        reg = ToolRegistry()
        m = await connect_all(
            {
                "bad": ServerConfig("bad", "stdio", command="x"),
                "good": ServerConfig("good", "stdio", command="y"),
            },
            reg,
            transport_factory=factory,
        )
        assert "bad" not in m.handles and "good" in m.handles
        assert any("bad" in w for w in m.warnings)
        assert reg.get("mcp__good__t1") is not None

    async def test_aclose_all(self):
        from mewcode.mcp.config import ServerConfig

        closed = []

        class T(_FakeTransport):
            async def aclose(self):
                closed.append(1)

        reg = ToolRegistry()
        m = await connect_all(
            {"s": ServerConfig("s", "stdio", command="x")},
            reg,
            transport_factory=lambda c: T(),
        )
        await m.aclose()
        assert closed


async def test_cancel_handshake_closes_new_and_connected_transports():
    import asyncio
    from mewcode.mcp.config import ServerConfig

    connecting = asyncio.Event()

    class Waiting(_FakeTransport):
        async def _send(self, msg):
            connecting.set()
            await asyncio.Future()

    transports = {"ready": _FakeTransport(), "waiting": Waiting()}
    servers = {key: ServerConfig(key, "stdio", command="x") for key in transports}
    task = asyncio.create_task(connect_all(
        servers, ToolRegistry(), transport_factory=lambda cfg: transports[cfg.name],
    ))
    await asyncio.wait_for(connecting.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert all(t._closed and not t.pending._pending for t in transports.values())
