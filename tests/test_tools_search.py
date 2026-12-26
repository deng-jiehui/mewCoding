"""find_files / search_code 单测。"""

import pytest

from mewcode.tools.base import ToolContext
from mewcode.tools.search import FindFilesTool, SearchCodeTool


@pytest.fixture
def ctx(tmp_path):
    # 目录树：正常文件 + 排除目录干扰项
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("def foo():\n    pass\n", encoding="utf-8")
    (tmp_path / "src" / "b.txt").write_text("foo bar\n", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "c.py").write_text("secret\n", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "d.py").write_text("foo()\n", encoding="utf-8")
    return ToolContext(cwd=tmp_path)


async def test_find_glob(ctx, tmp_path):
    r = await FindFilesTool().run(ctx, pattern="*.py")
    assert r.content.startswith("无匹配文件")  # 顶层无 .py
    r2 = await FindFilesTool().run(ctx, pattern="**/*.py")
    assert "src" in r2.content and "a.py" in r2.content
    # .git / node_modules 排除
    assert "c.py" not in r2.content and "d.py" not in r2.content


async def test_find_no_match_and_bad_dir(ctx):
    r = await FindFilesTool().run(ctx, pattern="*.zzz")
    assert not r.is_error and "无匹配" in r.content
    r2 = await FindFilesTool().run(ctx, pattern="*.py", path="nonexist")
    assert r2.is_error


async def test_search_regex_output_format(ctx):
    r = await SearchCodeTool().run(ctx, pattern="def foo")
    assert not r.is_error
    assert "a.py:1: def foo():" in r.content
    # 排除目录命中不进结果
    r2 = await SearchCodeTool().run(ctx, pattern="foo")
    assert "d.py" not in r2.content  # node_modules 排除


async def test_search_include_filter(ctx):
    r = await SearchCodeTool().run(ctx, pattern="foo", include="*.txt")
    assert "b.txt:1: foo bar" in r.content
    assert "a.py" not in r.content


async def test_search_bad_regex(ctx):
    r = await SearchCodeTool().run(ctx, pattern="([bad")
    assert r.is_error and "正则" in r.content


async def test_search_one_file_keeps_include_size_and_binary_guards(ctx):
    tool = SearchCodeTool()
    result = await tool.run(ctx, pattern="foo", path="src/a.py")
    assert "a.py:1: def foo():" in result.content and "b.txt" not in result.content
    assert (
        "无匹配"
        in (
            await tool.run(ctx, pattern="foo", path="src/a.py", include="*.txt")
        ).content
    )
    for data in (b"foo\0binary", b"foo" + b" " * 1_048_576):
        (ctx.cwd / "src" / "x.dat").write_bytes(data)
        assert (
            "无匹配" in (await tool.run(ctx, pattern="foo", path="src/x.dat")).content
        )


async def test_search_file_refuses_excluded_and_outside_paths(ctx):
    for path in (".git/c.py", "node_modules/d.py", "../outside.py"):
        result = await SearchCodeTool().run(ctx, pattern=".", path=path)
        assert "secret" not in result.content and "foo()" not in result.content
        assert result.is_error or "无匹配" in result.content
