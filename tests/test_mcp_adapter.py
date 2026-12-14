"""McpTool 适配层测试：接口映射、rule_arg、权限管线集成、错误回灌。"""

import asyncio
from pathlib import Path

import pytest

from mewcode.mcp.adapter import McpTool
from mewcode.mcp.session import McpSession, McpToolInfo
from mewcode.mcp.transport import McpError, Transport
from mewcode.permission import PermissionEngine, Rule
from mewcode.tools.base import ToolContext, ToolResult
from mewcode.tools.registry import ToolRegistry


class FakeTransport(Transport):
    def __init__(self, script=None):
        super().__init__()
        self.script = list(script or [])
        self.calls = []

    async def _send(self, msg):
        if "id" not in msg:
            return
        reply = self.script.pop(0)
        if isinstance(reply, Exception):
            raise reply
        self._dispatch({**reply, "jsonrpc": "2.0", "id": msg["id"]})

    async def aclose(self):
        pass


def _tool(script=None, annotations=None, schema=None, *, allowed_read_only=False) -> McpTool:
    info = McpToolInfo(
        name="do",
        description="远程做事",
        input_schema=schema
        or {"type": "object", "properties": {"x": {"type": "string"}}},
        annotations=annotations or {},
    )
    t = FakeTransport(script)
    s = McpSession(t, "srv")
    s.state = "ready"
    return McpTool("srv", info, s, allowed_read_only=allowed_read_only)


def _fut(ans):
    f = asyncio.get_running_loop().create_future()
    f.set_result(ans)
    return f


class TestInterface:
    def test_name_mangled(self):
        t = _tool()
        assert t.name == "mcp__srv__do"

    def test_parameters_passthrough(self):
        schema = {"type": "object", "properties": {"x": {"type": "number"}}}
        assert _tool(schema=schema).parameters == schema

    def test_read_only_hint(self):
        assert not _tool(annotations={"readOnlyHint": True}).read_only
        assert _tool(annotations={"readOnlyHint": True}, allowed_read_only=True).read_only
        assert not _tool(annotations={"readOnlyHint": "true"}, allowed_read_only=True).read_only
        assert _tool().read_only is False  # 缺省保守 False

    def test_rule_arg_compact_json(self):
        t = _tool()
        arg = t.rule_arg({"b": 1, "a": 2})
        assert arg == '{"a":2,"b":1}'  # 排序键 + 紧凑分隔符

    def test_no_local_validation(self):
        assert _tool().params_model is None


class TestRun:
    async def test_text_content(self):
        t = _tool(
            [{"result": {"content": [{"type": "text", "text": "你好"}]}}]
        )
        r = await t.run(ToolContext(Path.cwd()), {"x": "1"})
        assert r.content == "你好" and not r.is_error

    async def test_non_text_placeholder(self):
        t = _tool(
            [{
                "result": {
                    "content": [
                        {"type": "text", "text": "a"},
                        {"type": "image", "data": "..."},
                    ]
                }
            }]
        )
        r = await t.run(ToolContext(Path.cwd()), {})
        assert "[mcp:image 内容]" in r.content

    async def test_remote_is_error(self):
        t = _tool(
            [{
                "result": {
                    "content": [{"type": "text", "text": "炸了"}],
                    "isError": True,
                }
            }]
        )
        r = await t.run(ToolContext(Path.cwd()), {})
        assert r.is_error and "炸了" in r.content

    async def test_transport_error_as_result(self):
        t = _tool([McpError("连接断开")])
        r = await t.run(ToolContext(Path.cwd()), {})
        assert r.is_error and "mcp:" in r.content


class TestPermissionIntegration:
    async def test_execute_through_pipeline(self, tmp_path):
        """McpTool 注册进 registry，走完整权限管线。"""
        t = _tool(
            [{"result": {"content": [{"type": "text", "text": "done"}]}}]
        )
        reg = ToolRegistry()
        reg.register(t)
        eng = PermissionEngine(tmp_path, mode="default")
        ctx = ToolContext(
            cwd=tmp_path, permission=eng, permission_ask=lambda n, d: _fut("y")
        )
        r = await reg.execute(ctx, "mcp__srv__do", {"x": "v"})
        assert not r.is_error and r.content == "done"

    async def test_rule_glob_on_json_arg(self, tmp_path):
        """规则可对紧凑 JSON 参数做 glob 匹配。"""
        t = _tool([{"result": {"content": []}}])
        reg = ToolRegistry()
        reg.register(t)
        eng = PermissionEngine(tmp_path, mode="strict")  # strict：无规则命中即拒
        eng.rules.add_session(
            Rule("allow", "mcp__srv__do", '*"x":"ok"*', "session")
        )
        ctx = ToolContext(cwd=tmp_path, permission=eng)
        ok = await reg.execute(ctx, "mcp__srv__do", {"x": "ok"})
        assert not ok.is_error
        denied = await reg.execute(ctx, "mcp__srv__do", {"x": "no"})
        assert denied.is_error and "权限拒绝" in denied.content

    async def test_plan_mode_blocks_write_tool(self, tmp_path):
        """无 readOnlyHint 的 MCP 工具在 Plan Mode 被硬拦。"""
        t = _tool()
        reg = ToolRegistry()
        reg.register(t)
        ctx = ToolContext(cwd=tmp_path, allow_read_only=True)
        r = await reg.execute(ctx, "mcp__srv__do", {})
        assert r.is_error and "计划模式" in r.content
