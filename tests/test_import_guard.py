"""整段改写后仍然使用的导入不能无声丢失。"""

import pytest

from mewcode.tools import ToolContext, default_registry
from mewcode.turn import TurnState

BODY = "def process(data):\n    return convert(data)\n"
BEFORE = "from codec import decode as convert\n\n" + BODY


@pytest.mark.parametrize("mode", ["lines", "exact", "write"])
async def test_lost_import_rejected_before_any_mutation(tmp_path, mode):
    path = tmp_path / "module.py"
    path.write_bytes(BEFORE.encode())
    ctx = ToolContext(tmp_path, syntax_guard="verified", turn=TurnState())
    registry = default_registry()
    try:
        args = {"path": path.name}
        await registry.execute(ctx, "read_file", args)
        spans = ctx.read_spans.copy()
        name = "edit_file"
        if mode == "write":
            name = "write_file"
            args["content"] = BODY
        elif mode == "lines":
            args.update(start_line=1, end_line=4, new_string=BODY.rstrip())
        else:
            args.update(old_string="from codec import decode as convert", new_string="")
        result = await registry.execute(ctx, name, args)
        assert result.is_error and "移除了仍在使用的导入" in result.content
        assert "convert" not in result.content
        assert path.read_bytes() == BEFORE.encode()
        assert spans and spans == ctx.read_spans
        assert not ctx.turn.changed_workspaces()
    finally:
        await ctx.session.aclose()


@pytest.mark.parametrize(
    ("before", "after", "guard"),
    [
        (BEFORE, "def process(data): return data", "verified"),
        (BEFORE, "from other import convert\n" + BODY, "verified"),
        (BEFORE, "def convert(d): return d\n" + BODY, "verified"),
        (BEFORE, "def process(convert, data): return convert(data)", "verified"),
        (BEFORE, "def process(data): return 'convert(data)'", "verified"),
        (BEFORE, BODY, None),
        (BODY, BODY + "\n", "verified"),
        ("from other import *\n" + BODY, BODY, "verified"),
        ("import os.path\nprint(os.path)\n", "print(os.path)\n", "blocked"),
    ],
)
async def test_import_guard_only_for_provable_losses(tmp_path, before, after, guard):
    path = tmp_path / "change.py"
    path.write_text(before, encoding="utf-8")
    ctx = ToolContext(tmp_path, syntax_guard="verified" if guard else None)
    try:
        result = await default_registry().execute(
            ctx, "write_file", {"path": path.name, "content": after}
        )
        assert result.is_error == (guard == "blocked")
    finally:
        await ctx.session.aclose()
