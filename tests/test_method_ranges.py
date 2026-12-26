"""局部读取后的方法边界和作用域保护。"""

import pytest

from mewcode.tools import ToolContext, default_registry

SOURCE = (
    "class Account:\n"
    "    def __init__(self, value):\n"
    "        self.value = value\n"
    "\n"
    "    def calculate(self, scale):\n"
    "        part = scale * self.value\n"
    "        return part + scale\n"
    "\n"
    "    def hidden_marker(self):\n"
    "        return self.value\n"
)
REPLACEMENT = "    def __init__(self, value=1):\n        self.value = value"


@pytest.mark.parametrize("eol", ["\n", "\r\n"])
async def test_preserve_unedited_method_tail_and_read_permission(tmp_path, eol):
    target = tmp_path / "model.py"
    before = SOURCE.replace("\n", eol).encode()
    target.write_bytes(before)
    ctx = ToolContext(tmp_path, syntax_guard="verified")
    tools = default_registry()
    try:
        await tools.execute(ctx, "read_file", {"path": "model.py", "limit": 6})
        params = {
            "path": "model.py",
            "start_line": 2,
            "end_line": 6,
            "new_string": REPLACEMENT,
        }
        result = await tools.execute(ctx, "edit_file", params)
        assert result.is_error and "跨" in result.content
        assert all(k not in result.content for k in ("part", "scale", "hidden_marker"))
        assert target.read_bytes() == before
        assert target.resolve() in ctx.read_spans
        result = await tools.execute(ctx, "edit_file", {**params, "end_line": 3})
        assert not result.is_error
        assert b"value=1" in target.read_bytes()
        assert b"return part + scale" in target.read_bytes()
    finally:
        await ctx.session.aclose()


@pytest.mark.parametrize(
    ("guard", "last", "replacement"),
    [
        (None, 6, REPLACEMENT),
        ("verified", 7, REPLACEMENT),
        (
            "verified",
            6,
            REPLACEMENT + "\n    def compute(self, scale):\n        part = scale",
        ),
        ("verified", 3, REPLACEMENT + "\n        self.extra = late_bound"),
    ],
)
async def test_normal_staging_and_complete_or_bound_rewrites_are_allowed(
    tmp_path, guard, last, replacement
):
    target = tmp_path / "model.py"
    target.write_text(SOURCE, encoding="utf8")
    ctx = ToolContext(tmp_path, syntax_guard=guard)
    reg = default_registry()
    try:
        await reg.execute(ctx, "read_file", {"path": "model.py"})
        result = await reg.execute(
            ctx,
            "edit_file",
            {
                "path": "model.py",
                "start_line": 2,
                "end_line": last,
                "new_string": replacement,
            },
        )
        assert not result.is_error
        assert replacement in target.read_text(encoding="utf8")
    finally:
        await ctx.session.aclose()


async def test_partial_read_offers_only_fully_seen_definitions_in_line_menu(tmp_path):
    (tmp_path / "model.py").write_bytes(SOURCE.encode())
    ctx = ToolContext(tmp_path)
    reg = default_registry()
    try:
        await reg.execute(
            ctx, "read_file", {"path": "model.py", "offset": 2, "limit": 6}
        )
        editor = reg.get("edit_file")
        spec = editor.action_spec(ctx)
        assert "start_line" in spec.parameters["required"]
        assert (
            "__init__ 2-3" in spec.description and "calculate 5-7" in spec.description
        )
        assert (
            "Account" not in spec.description
            and "hidden_marker" not in spec.description
        )
        await reg.execute(
            ctx, "read_file", {"path": "model.py", "offset": 5, "limit": 2}
        )
        assert "calculate" not in editor.action_spec(ctx).description
        assert "__init__" not in editor.action_spec(ctx).description
    finally:
        await ctx.session.aclose()


async def test_multiple_files_limit_help_to_the_last_displayed_scope(tmp_path):
    source = (
        "class Ledger:\n"
        "    @staticmethod\n"
        "    async def summarize():\n"
        "        return 3\n"
        "    def other(self):\n"
        "        return self\n"
    )
    (tmp_path / "model.py").write_bytes(SOURCE.encode())
    path = tmp_path / "sub"
    path.mkdir()
    (path / "model.py").write_bytes(source.encode())
    ctx = ToolContext(tmp_path)
    reg = default_registry()
    try:
        await reg.execute(ctx, "read_file", {"path": "model.py"})
        await reg.execute(
            ctx, "read_file", {"path": "sub/model.py", "offset": 2, "limit": 3}
        )
        editor = reg.get("edit_file")
        help_text = editor.action_spec(ctx).description
        assert "sub/model.py" in help_text and "summarize 2-4" in help_text
        assert "calculate" not in help_text and "other" not in help_text
        assert str(tmp_path) not in help_text
        assert "summarize" not in editor.action_spec(ctx, prefer_lines=True).description
        await reg.execute(
            ctx, "read_file", {"path": "sub/model.py", "offset": 3, "limit": 2}
        )
        assert "summarize" not in editor.action_spec(ctx).description
    finally:
        await ctx.session.aclose()
