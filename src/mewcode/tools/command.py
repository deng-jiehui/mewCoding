"""run_command：在工作目录执行 shell 命令。"""

from __future__ import annotations

import asyncio

from pydantic import BaseModel, Field

from mewcode.tools.base import Tool, ToolContext, ToolResult

# create_subprocess_shell 跟随系统：Windows → %COMSPEC% /c，POSIX → sh -c（spec §5）


class RunCommandParams(BaseModel):
    command: str = Field(description="要执行的命令")
    timeout: int = Field(default=60, description="超时秒数，默认 60")


class RunCommandTool(Tool):
    name = "run_command"
    description = (
        "在工作目录执行 shell 命令，返回 exit code + stdout + stderr。"
        "仅用于构建、测试、脚本等专用工具无法完成的操作；"
        "读文件、找文件、搜代码请用 read_file / find_files / search_code。"
        "命令执行前会向用户确认。"
    )
    params_model = RunCommandParams
    requires_confirmation = True
    # registry 硬超时兜底；实际超时由 run 内 wait_for（用 arguments.timeout）控制
    timeout = 610.0

    def confirm_text(self, arguments: dict) -> str:
        return str(arguments.get("command", ""))

    async def run(
        self, ctx: ToolContext, command: str, timeout: int = 60
    ) -> ToolResult:
        proc = await asyncio.create_subprocess_shell(
            command,
            cwd=ctx.cwd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(
                proc.communicate(), timeout=float(timeout or 60)
            )
        except (asyncio.TimeoutError, TimeoutError):
            proc.kill()
            await proc.wait()
            return ToolResult(f"命令执行超时（{timeout}s），已终止", is_error=True)

        parts = [f"exit code: {proc.returncode}"]
        if out:
            parts.append("stdout:\n" + out.decode("utf-8", errors="replace"))
        if err:
            parts.append("stderr:\n" + err.decode("utf-8", errors="replace"))
        # 非零 exit code 是命令本身的结果，不算工具错误（模型要看输出自行处理）
        return ToolResult("\n".join(parts))
