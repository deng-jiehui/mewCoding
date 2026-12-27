"""局部引入顶层类不应悄悄接收其余方法，也不能移除仍被立即继承的父类。"""

import pytest

from mewcode.tools import ToolContext, default_registry
from mewcode.tools.diagnostics import guard_method_edit

ORIGINAL = (
    "class Service(object):\n"
    "    def run(self):\n"
    "        return self.inspect()\n"
    "    def change(self):\n"
    "        return 'ok'\n"
    "    @staticmethod\n"
    "    async def unseen_method():\n"
    "        return 3\n"
)
INSERT = "class Helper:\n    pass"


@pytest.mark.parametrize("eol", ["\n", "\r\n"])
@pytest.mark.parametrize("large", [False, True])
async def test_untouched_methods_cannot_change_their_owner(tmp_path, eol, large):
    target = tmp_path / "service.py"
    source = ORIGINAL + ("# other\n" * 14000 if large else "")
    before = source.replace("\n", eol).encode()
    target.write_bytes(before)
    ctx = ToolContext(tmp_path, syntax_guard="verified")
    registry = default_registry()
    try:
        await registry.execute(ctx, "read_file", {"path": target.name, "limit": 5})
        change = {
            "path": target.name,
            "start_line": 4,
            "end_line": 5,
            "new_string": INSERT,
        }
        res = await registry.execute(ctx, "edit_file", change)
        assert res.is_error and "归属" in res.content and "预检未写入" in res.content
        assert "unseen_method" not in res.content and target.read_bytes() == before
        assert not (
            await registry.execute(
                ctx,
                "edit_file",
                {**change, "new_string": "    def change(self):\n        return 4"},
            )
        ).is_error
        assert "unseen_method" in target.read_text(encoding="utf8")
    finally:
        await ctx.session.aclose()


def test_renaming_a_live_base_class_has_no_name_disclosure():
    before = "class Parent:\n    pass\n\nclass Hidden(Parent):\n    pass\n"
    with pytest.raises(ValueError, match="父类") as exc:
        guard_method_edit(before.encode(), before.replace("Parent:", "Other:"), 1, 2)
    assert "Hidden" not in str(exc.value) and "Parent" not in str(exc.value)


@pytest.mark.parametrize(
    "source,first,last,replacement",
    [
        (ORIGINAL, 4, 8, INSERT),
        (ORIGINAL, 4, 5, "    class Nested:\n        pass"),
        (ORIGINAL, 4, 5, "    def change(self):\n        return 'class Text:'"),
        (ORIGINAL, 4, 5, "    info = '''\nclass Fake:\n    pass\n'''"),
        (
            "class Parent:\n    pass\nclass Child(Parent): pass\n",
            1,
            2,
            "class Other: pass\nParent = Other",
        ),
        (
            "class Parent: pass\nclass Child(Parent): pass\n",
            1,
            2,
            "class Other: pass\nclass Child(Other): pass",
        ),
        (
            "class Parent: pass\nclass Child(Parent): pass\n",
            1,
            1,
            "class Parent: pass\nclass Extra: pass",
        ),
        (
            "class Parent: pass\nclass Child(Parent): pass\n",
            1,
            1,
            "class Other: pass\nfrom common import Parent",
        ),
        ("class Parent: pass\nclass Child(Parent): pass\n", 1, 1, "class Other("),
        (
            "from myapp import *\nclass Parent: pass\nclass Child(Parent): pass\n",
            2,
            2,
            "class Other: pass",
        ),
    ],
)
def test_deliberate_moves_bindings_and_ambiguous_sources_are_not_blocked(
    source, first, last, replacement
):
    lines = source.splitlines()
    lines[first - 1 : last] = replacement.splitlines()
    guard_method_edit(source.encode(), "\n".join(lines) + "\n", first, last)


def test_class_delimiter_can_be_a_tab_and_not_a_literal_in_an_example():
    changed = ORIGINAL.replace(
        "    def change(self):\n        return 'ok'", "class\tAdded:\n    pass"
    )
    with pytest.raises(ValueError, match="归属"):
        guard_method_edit(ORIGINAL.encode(), changed, 4, 5)
    wrapped = 'TEXT = """\n' + ORIGINAL + '"""\n'
    guard_method_edit(wrapped.encode(), 'TEXT = """\n' + changed + '"""\n', 5, 6)
