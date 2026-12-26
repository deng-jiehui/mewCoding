"""同名方法和本文件基类定位只提供导航，不能伪造行命中或取得编辑授权。"""

import pytest

from mewcode.tools.base import ToolContext
from mewcode.tools.search import SearchCodeTool

CODE = """
class Base:
    def run(self, source):
        return convert(source)

class Primary(Base):
    @property
    def run(self):
        return convert(self.raw)

class Secondary(Base):
    async def run(self, payload):
        return convert(payload)
"""


@pytest.fixture
def context(tmp_path):
    (tmp_path / "worker.py").write_text(CODE, "utf8")
    return ToolContext(cwd=tmp_path)


async def test_python_search_keeps_raw_matches_separate_from_method_locations(context):
    result = await SearchCodeTool().run(context, r"return convert\(")
    body, sep, guide = result.content.partition("仅供定位")
    assert sep and "read_file" in guide
    assert body.splitlines()[:3] == [
        "worker.py:4:         return convert(source)",
        "worker.py:9:         return convert(self.raw)",
        "worker.py:13:         return convert(payload)",
    ]
    assert "Base.run@3" in guide and "Primary.run@8" in guide
    assert "Secondary.run@12" in guide and "Base@2" in guide
    assert not context.read_spans
    assert "return convert" not in guide


async def test_pagination_does_not_show_context_of_other_matches(context):
    result = await SearchCodeTool().run(context, "def run", offset=2, limit=1)
    assert "Primary.run@8" in result.content and "Base@2" in result.content
    assert "Base.run@" not in result.content and "Secondary" not in result.content
    assert result.content.splitlines()[-1].endswith("缩小范围]")


async def test_failed_long_regex_gives_base_in_same_allowed_file(context):
    result = await SearchCodeTool().run(context, r"Primary\(key='opaque'\)")
    assert result.content.startswith("无匹配")
    assert "worker.py:6" in result.content
    assert "Base@2" in result.content
    assert "return convert" not in result.content and "Secondary" not in result.content
    assert "非正则命中" in result.content


@pytest.mark.parametrize(
    "data",
    [
        "class Base: pass\nclass Primary(Base):\n    broken(\n",
        "class Primary(Other): pass\n",
        "class Base: pass\nclass Base: pass\nclass Primary(Base): pass\n",
        "class Base: pass\nclass Primary(mod.Base): pass\n",
        "class Base: pass\nclass Primary(get_base()): pass\n",
        "class Base: pass\nclass Primary(Base): pass\n" + "#\n" * 25000,
        "class Base: pass\ntext = '''\nclass Primary(Base): pass\n'''\n",
    ],
)
async def test_uncertain_inheritance_cannot_create_a_base_hint(context, data):
    (context.cwd / "worker.py").write_text(data, encoding="utf8")
    result = await SearchCodeTool().run(context, r"Primary\(x\)")
    assert "Base@" not in result.content


async def test_filtered_paths_and_file_contents_do_not_add_hidden_references(context):
    hidden = context.cwd / ".git"
    hidden.mkdir()
    (hidden / "hidden.py").write_text(CODE.replace("Base", "Hidden"), "utf8")
    (context.cwd / "notes.txt").write_text(CODE.replace("Base", "TextOnly"), "utf8")
    (context.cwd / "filtered.py").write_text(CODE.replace("Base", "Filtered"), "utf8")
    result = await SearchCodeTool().run(context, "def run", include="worker.py")
    assert "Primary.run@" in result.content
    assert not any(k in result.content for k in ("Hidden", "Filtered", "TextOnly"))
    assert not context.read_spans


async def test_guesses_do_not_expand_with_unbounded_or_unsafe_identifiers(context):
    body = "\n".join(
        f"class Worker{i}:\n    def run(self):\n        return 1" for i in range(100)
    )
    body += "\nclass passwordReset:\n    def run(self): pass\n"
    (context.cwd / "worker.py").write_text(body, encoding="utf8")
    result = await SearchCodeTool().run(context, "def run", limit=150)
    assert "passwordReset" not in result.content
    assert len(result.content.encode()) <= 8520
    assert 0 < result.content.count(".run@") <= 16
