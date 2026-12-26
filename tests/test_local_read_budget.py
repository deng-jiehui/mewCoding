"""本机长任务中，大段读取不能挤掉当前问题，也不能给未展示的行授予编辑权限。"""

import re

import pytest

from mewcode.agent.loop import AgentLoop
from mewcode.agent.progress import TurnProgress
from mewcode.providers.base import ToolCallDone
from mewcode.tools import ToolContext, ToolResult, default_registry
from mewcode.turn import TurnState


async def read(loop, **kwargs):
    guard = kwargs.pop("guard", "verified")
    call = ToolCallDone("r", "read_file", {"path": "data.txt", **kwargs})
    events = [e async for e in loop._execute([call], syntax_guard=guard)]
    return events[-1].result


async def test_only_verified_local_reads_use_smaller_pages(tmp_path):
    path = tmp_path / "data.txt"
    lines = [f"record-{n:04} " + "x" * 68 for n in range(1000)]
    path.write_text("\n".join(lines), encoding="utf-8")
    ctx = ToolContext(tmp_path, turn=TurnState())
    loop = AgentLoop(None, default_registry(), ctx)
    normal = await read(loop, limit=500, guard=None)
    assert len(normal.content.encode()) > 24 * 1024
    result = await read(loop, limit=500)
    assert not result.is_error and len(result.content.encode()) <= 16 * 1024
    rows = [s.split("│", 1)[1] for s in result.content.splitlines() if "│" in s]
    assert rows == lines[: len(rows)] and 100 < len(rows) < 500
    span = ctx.read_spans[path]
    assert (span.first, span.last) == (1, len(rows))
    start = int(re.search(r"offset=(\d+)", result.content)[1])
    assert start == len(rows) + 1
    edit = await loop._reg.execute(
        ctx,
        "edit_file",
        {
            "path": path.name,
            "start_line": start,
            "end_line": start,
            "new_string": "bad",
        },
    )
    assert edit.is_error and lines[start - 1] in path.read_text(encoding="utf-8")
    later = await read(loop, offset=start, limit=500)
    assert f"{start}│{lines[start - 1]}" in later.content
    assert ctx.read_spans[path].first == start
    assert (await read(loop, limit=500, guard=None)).content == normal.content


async def test_large_single_line_can_still_be_obtained(tmp_path):
    path = tmp_path / "data.txt"
    path.write_text("x" * 20000 + "\nnext", encoding="utf-8")
    ctx = ToolContext(tmp_path, turn=TurnState())
    loop = AgentLoop(None, default_registry(), ctx)
    result = await read(loop, limit=500)
    assert "limit=1" in result.content and path not in ctx.read_spans
    exact = await read(loop, limit=1)
    assert "x" * 20000 in exact.content and ctx.read_spans[path].last == 1


@pytest.mark.parametrize(
    ("change", "repeat"),
    [
        ("limit", True),
        ("page", False),
        ("path", False),
        ("offset", False),
        ("edit", False),
    ],
)
def test_changing_only_limit_cannot_disguise_identical_page(change, repeat):
    state = TurnProgress()
    for i in (1, 2):
        path = "other" if i == 2 and change == "path" else "main"
        offset = 4 if i == 2 and change == "offset" else 1
        call = ToolCallDone(
            "r", "read_file", {"path": path, "limit": i * 500, "offset": offset}
        )
        content = "same" if i == 1 or change != "page" else "other"
        state.observe([call], {"r": ToolResult(content)})
        if i == 1 and change == "edit":
            state.observe([ToolCallDone("e", "edit_file", {})], {"e": ToolResult("ok")})
    assert ("read_file" in state.repeated) is repeat
