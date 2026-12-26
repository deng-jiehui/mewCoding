"""本机可信验收的行编辑不应悄悄破坏未展示的调用方。"""

import pytest

from mewcode.tools import ToolContext, default_registry
from mewcode.turn import TurnState

MODEL = (
    "class Gate:\n"
    "    def run(self):\n"
    "        return self.ready()\n"
    "    def ready(self):\n"
    "        return True\n"
    "    def caller_secret(self):\n"
    "        return self.ready()\n"
)
MASK = "    def run(self):\n        return execute(unbound_value)"
OPTION = (
    "    def __init__(self, tag=None):\n"
    "        if tag is not None:\n"
    "            self.tag = tag\n"
    "    def render(self):\n"
    "        if self.tag is not None:\n"
    "            return self.tag"
)


async def replace_methods(tmp_path, before, change, guard="verified"):
    path = tmp_path / "code.py"
    path.write_bytes(before.encode())
    ctx = ToolContext(tmp_path, turn=TurnState(), syntax_guard=guard)
    registry = default_registry()
    try:
        read = await registry.execute(
            ctx, "read_file", {"path": path.name, "offset": 2, "limit": 4}
        )
        assert not read.is_error and "caller_secret" not in read.content
        result = await registry.execute(
            ctx,
            "edit_file",
            {
                "path": path.name,
                "start_line": 2,
                "end_line": 5,
                "new_string": change,
            },
        )
        if result.is_error:
            assert path.read_bytes() == before.encode()
            assert path.resolve() in ctx.read_spans
            assert not ctx.turn.changed_workspaces()
            assert (
                "caller_secret" not in result.content
                and "unbound_value" not in result.content
            )
        return result
    finally:
        await ctx.session.aclose()


async def test_reject_deleted_method_still_called_and_new_unresolved_reference(
    tmp_path,
):
    result = await replace_methods(tmp_path, MODEL, MASK)
    assert result.is_error and "方法" in result.content and "调用" in result.content


async def test_reject_new_optional_assignment_and_direct_none_test(tmp_path):
    result = await replace_methods(
        tmp_path, MODEL.replace("self.ready()", "True"), OPTION
    )
    assert result.is_error and "初始化" in result.content and "None" in result.content


@pytest.mark.parametrize(
    ("before", "replacement", "guard"),
    [
        (MODEL, MASK, None),
        (MODEL, OPTION, None),
        (MODEL, MASK + "\n    def ready(self): return True", "verified"),
        (MODEL, "    def run(self): return True", "verified"),
        (MODEL.replace("self.ready()", "True"), MASK, "verified"),
        (MODEL.replace("Gate:", "Gate(Base):"), MASK, "verified"),
        (MODEL.replace("Gate:", "Gate(Base):"), OPTION, "verified"),
        (MODEL + "    tag = None\n", OPTION, "verified"),
        (MODEL, OPTION.replace("if tag is not None:", "if True:"), "verified"),
        (
            MODEL,
            OPTION.replace(
                "self.tag is not None", "getattr(self, 'tag', None) is not None"
            ),
            "verified",
        ),
        (
            MODEL,
            OPTION.replace(
                "        if self.tag",
                "        if not hasattr(self, 'tag'):\n            return\n        if self.tag",
            ),
            "verified",
        ),
        (
            MODEL,
            OPTION.replace(
                "if tag is not None:",
                "if tag is None:\n            raise ValueError\n        if tag is not None:",
            ),
            "verified",
        ),
        (MODEL + "    def __getattr__(self, key): return None\n", OPTION, "verified"),
        (
            MODEL,
            OPTION.replace("        if tag", "        self.tag = None\n        if tag"),
            "verified",
        ),
    ],
)
async def test_ordinary_staging_and_ambiguous_edits_are_not_blocked(
    tmp_path, before, replacement, guard
):
    result = await replace_methods(tmp_path, before, replacement, guard)
    assert not result.is_error, result.content


@pytest.mark.parametrize(
    ("before", "change"),
    [
        (
            MODEL,
            "    def run(self):\n        self.ready = callback\n        return self.ready()",
        ),
        (MODEL + "    def __new__(cls): return build(cls)\n", OPTION),
        (MODEL + "    def __setattr__(self, key, value): pass\n", OPTION),
        (
            MODEL,
            OPTION.replace(
                "        if tag", "        setattr(self, 'tag', None)\n        if tag"
            ),
        ),
        (
            MODEL,
            OPTION.replace(
                "        if tag", "        self._load_options()\n        if tag"
            ),
        ),
    ],
)
async def test_dynamic_initialization_must_not_be_treated_as_definite_breakage(
    tmp_path, before, change
):
    result = await replace_methods(tmp_path, before, change)
    assert not result.is_error, result.content
