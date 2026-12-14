"""文件三件套单测：read_file / write_file / edit_file。"""

from pathlib import Path

import pytest

from mewcode.tools.base import ToolContext
from mewcode.tools.file_tools import EditFileTool, ReadFileTool, WriteFileTool


@pytest.fixture
def ctx(tmp_path):
    return ToolContext(cwd=tmp_path)


async def test_read_with_line_numbers(ctx, tmp_path):
    (tmp_path / "a.txt").write_text("第一行\n第二行\n第三行\n", encoding="utf-8")
    r = await ReadFileTool().run(ctx, path="a.txt")
    assert not r.is_error
    assert "1│第一行" in r.content and "3│第三行" in r.content
    assert "共 3 行" in r.content


async def test_read_offset_limit(ctx, tmp_path):
    (tmp_path / "a.txt").write_text("".join(f"L{i}\n" for i in range(1, 11)), encoding="utf-8")
    r = await ReadFileTool().run(ctx, path="a.txt", offset=3, limit=2)
    assert "3│L3" in r.content and "4│L4" in r.content and "L5" not in r.content


async def test_read_missing_and_binary(ctx, tmp_path):
    r = await ReadFileTool().run(ctx, path="nope.txt")
    assert r.is_error and "不存在" in r.content
    (tmp_path / "bin.dat").write_bytes(b"\x00\x01\x02")
    r2 = await ReadFileTool().run(ctx, path="bin.dat")
    assert r2.is_error and "二进制" in r2.content


async def test_write_creates_parents(ctx, tmp_path):
    r = await WriteFileTool().run(ctx, path="sub/dir/f.py", content="print(1)\n")
    assert not r.is_error and "字节" in r.content
    assert (tmp_path / "sub/dir/f.py").read_text() == "print(1)\n"


async def test_edit_unique_match(ctx, tmp_path):
    f = tmp_path / "a.py"
    f.write_text("foo\nbar\nbaz\n", encoding="utf-8")
    r = await EditFileTool().run(ctx, path="a.py", old_string="bar", new_string="BAR")
    assert not r.is_error
    assert f.read_text() == "foo\nBAR\nbaz\n"


async def test_edit_zero_and_multi_match(ctx, tmp_path):
    f = tmp_path / "a.py"
    f.write_text("x\nx\nx\n", encoding="utf-8")
    r0 = await EditFileTool().run(ctx, path="a.py", old_string="zzz", new_string="w")
    assert r0.is_error and "未找到原文" in r0.content
    r3 = await EditFileTool().run(ctx, path="a.py", old_string="x", new_string="w")
    assert r3.is_error and "匹配 3 处" in r3.content
    assert f.read_text() == "x\nx\nx\n"  # 未改动


async def test_edit_same_string(ctx, tmp_path):
    f = tmp_path / "a.py"
    f.write_text("same", encoding="utf-8")
    r = await EditFileTool().run(ctx, path="a.py", old_string="same", new_string="same")
    assert r.is_error and "相同" in r.content


async def test_file_tools_enforce_boundary_when_opening(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "data.txt"
    target.write_text("original", encoding="utf-8")
    try:
        (workspace / "alias").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("运行环境不支持创建目录符号链接")
    ctx = ToolContext(cwd=workspace)
    assert (await ReadFileTool().run(ctx, path="alias/data.txt")).is_error
    assert (await EditFileTool().run(ctx, path="alias/data.txt", old_string="original", new_string="edited")).is_error
    assert (await WriteFileTool().run(ctx, path="alias/new/data.txt", content="unwritten")).is_error
    assert target.read_text(encoding="utf-8") == "original"
    assert not (outside / "new").exists()
