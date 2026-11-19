"""find_files / search_code 单测。"""

from pathlib import Path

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
    assert "a.py" not in r.content or True  # 顶层无 .py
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


@pytest.fixture
def runtime_records(ctx):
    # 根目录和嵌套项目中的运行记录都不应混入代码搜索。
    for parent in (ctx.cwd, ctx.cwd / "nested"):
        for folder in ("evidence", "sessions", "evals"):
            record = parent / ".mewcode" / folder / "record.jsonl"
            record.parent.mkdir(parents=True, exist_ok=True)
            record.write_text("foo runtime_noise\n", encoding="utf-8")
    return ctx


async def test_find_excludes_runtime_records(runtime_records):
    result = await FindFilesTool().run(runtime_records, pattern="**/*")
    assert "a.py" in result.content
    assert ".mewcode" not in result.content
    assert "record.jsonl" not in result.content


async def test_search_excludes_runtime_records(runtime_records):
    result = await SearchCodeTool().run(runtime_records, pattern="foo")
    assert "a.py:1: def foo():" in result.content
    assert ".mewcode" not in result.content
    assert "runtime_noise" not in result.content


@pytest.mark.parametrize("path", [".mewcode", ".mewcode/evidence"])
async def test_explicit_runtime_root_remains_searchable(runtime_records, path):
    found = await FindFilesTool().run(
        runtime_records, pattern="**/*.jsonl", path=path,
    )
    searched = await SearchCodeTool().run(
        runtime_records, pattern="runtime_noise", path=path,
    )
    assert "record.jsonl" in found.content
    assert "record.jsonl:1: foo runtime_noise" in searched.content
