"""分页要让模型看到准确范围和下一段位置，不能据提纲改动未读内容。"""

import re

import pytest

from mewcode.tools import ToolContext, default_registry
from mewcode.turn import TurnState


@pytest.fixture
def reader(tmp_path):
    ctx = ToolContext(tmp_path, turn=TurnState())
    reg = default_registry()
    file = tmp_path / "large.py"

    async def call(tool="read_file", **values):
        return await reg.execute(ctx, tool, {"path": file.name, **values})

    return file, ctx, call


async def test_pages_are_contiguous_and_only_list_definition_names(reader):
    path, ctx, call = reader
    lines = ["# " + str(i) + " 示例" * 16 for i in range(402)]
    lines[368] = "class Resolver:  # marker-not-for-outline"
    lines[380] = "    def resolve(self, address): ..."
    path.write_bytes(("\n".join(lines) + "\n").encode())
    seen = []
    while len(seen) < len(lines):
        start = len(seen) + 1
        result = await call(offset=start)
        text = result.content
        assert len(text.encode()) <= 8192
        body = [s for s in text.splitlines() if re.match(r"^\d+│", s)]
        assert body
        seen.extend(body)
        assert f"显示 {start}-{len(seen)}" in text
        assert ctx.read_spans[path.resolve()].last == len(seen)
        if len(seen) < len(lines):
            assert f"offset={len(seen) + 1}" in text
        if start == 1:
            assert "369 Resolver" in text and "381 resolve" in text
            assert "marker-not-for-outline" not in text
            denied = await call(
                "edit_file", start_line=369, end_line=369, new_string=""
            )
            assert denied.is_error
    assert seen == [f"{i}│{v}" for i, v in enumerate(lines, 1)]
    assert "offset=" not in text


async def test_explicit_range_does_not_expose_names_or_other_lines(reader):
    path, _, call = reader
    path.write_bytes(b"x()\n" * 512 + b"def later(): pass\n")
    text = (await call(limit=250)).content
    assert "250│x()" in text and "251│" not in text and "later" not in text
    assert "显示 1-250" in text
    assert not (
        await call("edit_file", start_line=250, end_line=250, new_string="y()")
    ).is_error


async def test_partial_first_line_never_claims_a_complete_read(reader):
    path, ctx, call = reader
    path.write_bytes(("甲" * 13000 + "\nnext\n").encode())
    for kwargs in ({}, {"limit": 2}):
        text = (await call(**kwargs)).content
        assert "1-2" not in text and "已截断" in text
        assert "offset=2" in text and "next" not in text
        assert path.resolve() not in ctx.read_spans
        assert len(text.encode()) <= (30 * 1024 if kwargs else 8192)
    assert "2│next" in (await call(offset=2)).content


async def test_explicit_byte_cap_keeps_only_complete_lines_and_actual_end(reader):
    path, ctx, call = reader
    path.write_bytes(("江" * 120 + "\n").encode() * 130)
    text = (await call(limit=129)).content
    assert len(text.encode()) <= 30 * 1024
    span = ctx.read_spans[path.resolve()]
    assert 1 < span.last < 129 and f"显示 1-{span.last}" in text
    assert f"offset={span.last + 1}" in text
    assert all(
        line.split("│", 1)[1] == "江" * 120 for line in text.splitlines() if "│" in line
    )
