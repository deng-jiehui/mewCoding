"""仅提示可直接确认的接口变化，格式扩展仍由用户需求决定。"""

import pytest

from mewcode.tools import ToolContext, default_registry
from mewcode.tools.diagnostics import failure_hint
from mewcode.turn import TurnState


@pytest.mark.parametrize(
    ("before", "after", "advice"),
    [
        ("return {'a': 1}", "return {'a': 1, 'debug': 2}", True),
        ("return {'a': 1}", "return {'a': 2}", False),
        ("return {'a': 1}", "return {'a': 1, **extra}", False),
        ("return {'a': 1}", "return {k: 2}", False),
        ("return {'a': 1}", "return {'b': 1}", False),
        ("return {'a': 1}", "return {'a': 1, 'x': 1} if flag else {'a': 1}", False),
        ("return {'a': 1}", "return {'a': 1, 'x': 2}\n    return {'a': 1}", False),
        ("return (1, 2)", "return (1, 2, 3)", False),
    ],
)
async def test_introduced_fields_warn_without_rejecting_edits(
    tmp_path, before, after, advice
):
    path = tmp_path / "transform.py"
    prefix = "def report(k, flag, extra):\n    "
    path.write_text(prefix + before, encoding="utf-8")
    ctx = ToolContext(tmp_path, turn=TurnState(), syntax_guard="verified")
    try:
        result = await default_registry().execute(
            ctx,
            "edit_file",
            {"path": path.name, "old_string": before, "new_string": after},
        )
        assert (
            not result.is_error and path.read_text(encoding="utf-8") == prefix + after
        )
        assert ("返回对象新增字段" in result.content) is advice
        assert "debug" not in result.content
    finally:
        await ctx.session.aclose()


@pytest.mark.parametrize("wrapper", ["", "value", "data"])
def test_compare_nested_collection_types_only_in_explicit_pairs(wrapper):
    actual = '{"private_name": [{"k": 3}]}'
    if wrapper:
        actual = '{"' + wrapper + '":' + actual + "}"
    hint = failure_hint(
        'expected {"private_name": {"private_key": [3]}} actual ' + actual
    )
    assert "对象" in hint and "列表" in hint and "private" not in hint


def test_unrelated_object_and_list_in_log_do_not_create_a_hint():
    assert not failure_hint('input {"a":1} received {"a":[]}')
    assert not failure_hint('expected {"a":{}} actual {"a":null}')


def test_one_changed_branch_is_visible_only_for_verified_writes(tmp_path):
    from mewcode.tools.diagnostics import feedback

    original = (
        "def pack(mode, x):\n"
        "    if mode:\n"
        "        return {'payload': x}\n"
        "    return {'payload': x}\n"
    )
    edited = original.replace("'payload': x", "'payload': x, 'trace': mode", 1)
    args = (tmp_path / "pack.py", edited, original.encode(), edited)
    assert not feedback(*args)
    assert "返回对象新增字段" in feedback(*args, verified=True)


def test_nested_helpers_do_not_change_public_contract(tmp_path):
    from mewcode.tools.diagnostics import feedback

    original = (
        "def pack(x):\n"
        "    def inner():\n"
        "        return {'a': x}\n"
        "    return inner()['a']\n"
    )
    edited = original.replace("'a': x", "'a': x, 'trace': x")
    assert not feedback(
        tmp_path / "pack.py", edited, original.encode(), edited, verified=True
    )
