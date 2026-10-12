"""命令基础层测试：解析、注册冲突、查表、补全、分发。"""

import pytest

from mewcode.commands import (
    Command,
    CommandConflictError,
    CommandRegistry,
    dispatch,
    parse,
)


def cmd(name, **kw):
    async def noop(host, args):
        host.show(f"{name}:{args}")

    return Command(name=name, handler=noop, kind="local", desc=f"{name}命令", **kw)


class Host:
    """Mock CommandHost：记录全部调用。"""

    def __init__(self):
        self.shown = []
        self.sent = []
        self.plan = None
        self.quit_called = False

    def show(self, text, level="info"):
        self.shown.append((level, text))

    async def send_prompt(self, text):
        self.sent.append(text)

    def set_plan(self, on):
        self.plan = on

    def status_info(self):
        return {}

    def refresh_toolbar(self):
        pass

    def quit(self):
        self.quit_called = True


class TestParse:
    def test_basic(self):
        assert parse("/A b c") == ("a", "b c")
        assert parse("/help") == ("help", "")
        assert parse("  /x  y  ") == ("x", "y")

    def test_non_command(self):
        assert parse("hello") is None
        assert parse("") is None
        assert parse("/") is None
        assert parse("  ") is None

    def test_no_name(self):
        assert parse("/ x") is None  # 空格后才有名不算命令


class TestRegistry:
    def test_conflict_name(self):
        r = CommandRegistry()
        r.register(cmd("help"))
        with pytest.raises(CommandConflictError):
            r.register(cmd("help"))

    def test_conflict_alias(self):
        r = CommandRegistry()
        r.register(cmd("exit", aliases=("quit",)))
        with pytest.raises(CommandConflictError):
            r.register(cmd("quit"))

    def test_lookup_case(self):
        r = CommandRegistry([cmd("help")])
        assert r.lookup("HELP").name == "help"
        assert r.lookup("/Help").name == "help"
        assert r.lookup("nope") is None

    def test_alias_lookup(self):
        r = CommandRegistry([cmd("exit", aliases=("quit",))])
        assert r.lookup("quit").name == "exit"

    def test_complete_filters_hidden(self):
        r = CommandRegistry([
            cmd("help"),
            cmd("hidden_cmd", hidden=True),
        ])
        assert r.complete("/h") == ["/help"]
        assert "/hidden_cmd" not in r.complete("/")

    def test_complete_alias_included(self):
        r = CommandRegistry([cmd("permission", aliases=("mode",))])
        assert "/mode" in r.complete("/m")

    def test_help_lines_sorted(self):
        r = CommandRegistry([
            cmd("zz"),
            cmd("aa", aliases=("a1",)),
            cmd("hid", hidden=True),
        ])
        lines = r.help_lines()
        assert lines[0].startswith("  /aa")
        assert "别名: a1" in lines[0]
        assert not any("hid" in l for l in lines)


@pytest.mark.asyncio
class TestDispatch:
    async def test_routes_to_handler(self):
        r = CommandRegistry([cmd("echo")])
        h = Host()
        assert await dispatch("/echo hi", h, r) is True
        assert h.shown == [("info", "echo:hi")]

    async def test_non_command_returns_false(self):
        h = Host()
        assert await dispatch("正常输入", h, CommandRegistry()) is False
        assert h.shown == []

    async def test_unknown_command_warn(self):
        h = Host()
        assert await dispatch("/nope", h, CommandRegistry()) is True
        assert h.shown[0][0] == "warn" and "/help" in h.shown[0][1]

    async def test_handler_error_swallowed(self):
        async def bad(host, args):
            raise RuntimeError("炸了")

        r = CommandRegistry([
            Command(name="bad", handler=bad, kind="local", desc="x")
        ])
        h = Host()
        assert await dispatch("/bad", h, r) is True
        assert h.shown[0][0] == "error" and "炸了" in h.shown[0][1]
