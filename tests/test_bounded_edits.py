"""按整行编辑必须绑定同一轮、同一实际文件和未变化的内容。"""

import pytest

from mewcode.tools import ToolContext, default_registry
from mewcode.turn import TurnState


@pytest.fixture
def editor(tmp_path):
    path = tmp_path / "a.py"
    path.write_bytes(b"def foo():\r\n    a()\r\n    a()\r\n    b()")
    ctx = ToolContext(tmp_path, turn=TurnState())
    reg = default_registry()

    async def call(tool="edit_file", **args):
        return await reg.execute(ctx, tool, {"path": "a.py", **args})

    return path, ctx, reg, call


async def test_read_receipt_only_covers_directly_seen_range(editor):
    path, ctx, _, call = editor
    data = path.read_bytes()
    assert (await call(start_line=2, end_line=3, new_string="x")).is_error
    await call("read_file", offset=2, limit=2)
    assert (await call(start_line=1, end_line=3, new_string="x")).is_error
    assert (await call(start_line=3, end_line=4, new_string="x")).is_error
    assert data == path.read_bytes()
    result = await call(start_line=2, end_line=3, new_string="    x()\n    y()")
    assert not result.is_error, result.content
    assert path.read_bytes() == b"def foo():\r\n    x()\r\n    y()\r\n    b()"
    assert ctx.turn.changes
    assert (await call(start_line=2, end_line=3, new_string="other")).is_error


async def test_no_edit_after_external_change_even_outside_span(editor):
    path, _, _, call = editor
    await call("read_file")
    changed = path.read_bytes() + b"\nexternal()"
    path.write_bytes(changed)
    result = await call(start_line=2, end_line=3, new_string="")
    assert result.is_error and "变化" in result.content
    assert path.read_bytes() == changed
    await call("read_file")
    assert not (await call(start_line=2, end_line=3, new_string="")).is_error
    assert path.read_bytes() == b"def foo():\r\n    b()\nexternal()"


@pytest.mark.parametrize(
    "scope", ["other", "turn", "truncated", "different_file", "denied", "readonly"]
)
async def test_line_access_is_not_shared_or_promoted(editor, scope):
    path, ctx, reg, call = editor
    if scope == "truncated":
        path.write_bytes(b"x" * 40000 + b"\nlast\n")
    if scope == "other":
        await reg.execute(
            ToolContext(ctx.cwd, turn=ctx.turn), "read_file", {"path": "a.py"}
        )
    else:
        await call("read_file")
    if scope == "turn":
        ctx.turn = TurnState()
    if scope == "denied":
        ctx.allowed_tools = frozenset({"read_file"})
    if scope == "readonly":
        ctx.allow_read_only = True
    if scope == "different_file":
        path = ctx.cwd / "b.py"
        path.write_bytes((ctx.cwd / "a.py").read_bytes())
    original = path.read_bytes()
    result = await call(path=path.name, start_line=2, end_line=2, new_string="oops")
    assert result.is_error
    assert path.read_bytes() == original


@pytest.mark.parametrize(
    "extra",
    [
        {},
        {"start_line": 1},
        {"end_line": 1},
        {"start_line": False, "end_line": 1},
        {"start_line": 2, "end_line": 1},
        {"start_line": 0, "end_line": 1},
        {"old_string": "def foo():", "start_line": 2, "end_line": 2},
    ],
)
async def test_reject_ambiguous_locations_and_invalid_numbers(editor, extra):
    path, _, _, call = editor
    original = path.read_bytes()
    await call("read_file")
    result = await call(new_string="wrong", **extra)
    assert result.is_error and original == path.read_bytes()


async def test_crlf_and_final_newline_preserved_for_exact_and_numbered_edits(editor):
    path, _, _, call = editor
    await call("read_file")
    assert not (await call(start_line=4, end_line=4, new_string="    c()")).is_error
    assert not (
        await call(old_string="def foo():\r\n", new_string="def bar():\r\n")
    ).is_error
    assert path.read_bytes() == b"def bar():\r\n    a()\r\n    a()\r\n    c()"
    path.write_bytes(b"def x():\n    return True\n")
    assert not (await call(old_string="True", new_string="False")).is_error
    assert path.read_bytes() == b"def x():\n    return False\n"


async def test_no_fuzzy_matching_on_typo(editor):
    path, _, _, call = editor
    original = path.read_bytes()
    await call("read_file")
    reply = await call(old_string="def foo)):", new_string="bad")
    assert reply.is_error and "start_line" in reply.content
    assert path.read_bytes() == original


async def test_overlapping_exact_matches_are_ambiguous(editor):
    path, _, _, call = editor
    path.write_bytes(b"aaaaa")
    result = await call(old_string="aaa", new_string="z")
    assert result.is_error and path.read_bytes() == b"aaaaa"


async def test_exact_edit_does_not_reformat_other_lines(editor):
    path, _, _, call = editor
    path.write_bytes(b"a\r\nb\nc\rd\r\n")
    result = await call(old_string="b\nc\nd", new_string="Q")
    assert not result.is_error and path.read_bytes() == b"a\r\nQ\r\n"


async def test_line_edit_is_observed_by_existing_permission_engine(editor):
    from mewcode.permission.engine import PermissionEngine
    from mewcode.permission.rules import Rule

    path, ctx, _, call = editor
    data = path.read_bytes()
    ctx.permission = PermissionEngine(ctx.cwd, mode="strict")
    for name, action in [("read_file", "allow"), ("edit_file", "deny")]:
        ctx.permission.rules.add_session(Rule(action, name, "*", "session"))
    assert not (await call("read_file")).is_error
    result = await call(start_line=2, end_line=3, new_string="x")
    assert result.is_error and "权限拒绝" in result.content
    assert data == path.read_bytes()
