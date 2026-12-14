"""run_command：在工作目录执行 shell 命令。"""

from __future__ import annotations

import asyncio

from pydantic import BaseModel, Field

from mewcode.runtime.process import RunNotActiveError
from mewcode.tools.base import Tool, ToolContext, ToolResult
from mewcode.tools.process import IsolationError, command_sandbox_enabled, run_shell

# create_subprocess_shell 跟随系统：Windows → %COMSPEC% /c，POSIX → sh -c（spec §5）


class RunCommandParams(BaseModel):
    command: str = Field(description="要执行的命令")
    timeout: int = Field(default=60, ge=1, le=600, description="超时秒数，默认 60")


class RunCommandTool(Tool):
    name = "run_command"
    description = (
        "在工作目录执行 shell 命令，返回 exit code + stdout + stderr。"
        "仅用于构建、测试、脚本等专用工具无法完成的操作；"
        "读文件、找文件、搜代码请用 read_file / find_files / search_code。"
        "命令执行前会向用户确认。"
    )
    params_model = RunCommandParams
    may_change_workspace = True
    # 命令内路径无法静态判定，不走路径沙箱（黑名单/规则/ask 兜底）
    sandbox_path_param = None

    def rule_arg(self, arguments: dict) -> str | None:
        """规则匹配值取 command 整串。"""
        v = arguments.get("command")
        return None if v is None else str(v)
    # registry 硬超时兜底；实际超时由 run 内 wait_for（用 arguments.timeout）控制
    timeout = 610.0

    def __init__(self, *, isolated: bool | None = None) -> None:
        self._isolated = command_sandbox_enabled() if isolated is None else isolated

    async def run(
        self, ctx: ToolContext, command: str, timeout: int = 60
    ) -> ToolResult:
        try:
            if ctx.run is None:  # 独立调用工具时，调用者直接等待进程清理。
                output = await run_shell(command, ctx.cwd, timeout, isolated=self._isolated)
            else:
                output = await ctx.run.session.process_manager.run(
                    run_id=ctx.run.run_id, command=command, cwd=ctx.cwd,
                    timeout=timeout, isolated=self._isolated,
                )
        except (asyncio.TimeoutError, TimeoutError):
            return ToolResult(f"命令执行超时（{timeout}s），已终止", is_error=True, executed=True)
        except (RunNotActiveError, IsolationError, OSError) as error:
            return ToolResult(f"无法启动命令：{error}", is_error=True)

        if self._isolated and output.exit_code != 0 and output.stderr.startswith(("bwrap:", "sandbox-exec:")):
            return ToolResult(f"无法启用命令隔离：{output.stderr.strip()}", is_error=True)
        parts = [f"exit code: {output.exit_code}"]
        if output.stdout:
            parts.append("stdout:\n" + output.stdout)
        if output.stderr:
            parts.append("stderr:\n" + output.stderr)
        # 非零 exit code 是命令本身的结果，不算工具错误（模型要看输出自行处理）
        return ToolResult("\n".join(parts), exit_code=output.exit_code, executed=True)
