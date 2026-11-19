"""run_command 单测（命令用 sys.executable 造，跨平台）。"""

import sys
from pathlib import Path

import pytest

from mewcode.tools.base import ToolContext
from mewcode.tools.command import RunCommandTool


@pytest.fixture
def ctx(tmp_path):
    return ToolContext(cwd=tmp_path)


async def test_echo_success(ctx):
    r = await RunCommandTool().run(
        ctx, command=f'"{sys.executable}" -c "print(40+2)"'
    )
    assert not r.is_error
    assert "exit code: 0" in r.content and "42" in r.content
    assert r.exit_code == 0


async def test_nonzero_exit_and_stderr(ctx):
    r = await RunCommandTool().run(
        ctx,
        command=f'"{sys.executable}" -c "import sys; sys.stderr.write(\'err\'); sys.exit(3)"',
    )
    # 非零退出码是命令自身结果，不算工具错误
    assert not r.is_error
    assert "exit code: 3" in r.content and "err" in r.content
    assert r.exit_code == 3


async def test_timeout(ctx):
    r = await RunCommandTool().run(
        ctx,
        command=f'"{sys.executable}" -c "import time; time.sleep(30)"',
        timeout=1,
    )
    assert r.is_error and "超时" in r.content


async def test_cwd(ctx, tmp_path):
    # 在 ctx.cwd 下执行：打印当前目录名
    r = await RunCommandTool().run(
        ctx, command=f'"{sys.executable}" -c "import os; print(os.getcwd())"'
    )
    assert str(tmp_path) in r.content.replace("\\", "\\") or tmp_path.name in r.content


def test_run_command_exits_sandbox():
    """run_command 不走路径沙箱（命令内路径无法静态判定）。"""
    assert RunCommandTool().sandbox_path_param is None
