"""Skill 数据模型：stage1 索引项 / stage2 完整体 / 目录型专属脚本工具。"""

from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mewcode.errors import MewCodeError
from mewcode.tools.base import Tool, ToolContext, ToolResult
from mewcode.tools.process import command_sandbox_enabled, run_process


class SkillParseError(MewCodeError):
    """单个 skill 文件解析失败——跳过不阻断整体扫描。"""


@dataclass(frozen=True)
class SkillStub:
    """stage1 索引项：只含 frontmatter 元信息。"""

    name: str                        # 唯一名（小写，即斜杠命令名）
    desc: str                        # 一句话说明
    source: Path                     # 入口 .md（目录型为 SKILL.md）
    layer: str                       # project | user | builtin
    mtime: float                     # 热更新比对用
    tools: tuple[str, ...] = ()      # 工具白名单；空 = 不收窄
    mode: str = "shared"             # shared | fork
    history: int = 0                 # fork：主历史末 N 条种子
    model: str | None = None         # fork：覆盖模型
    dir_tools: tuple[str, ...] = ()  # 目录型专属工具名（stage1 即可校验）


@dataclass(frozen=True)
class Skill:
    """stage2 完整体：原始正文 + 专属工具实例。"""

    stub: SkillStub
    body: str                        # 原始 SOP（{{args}} 未渲染）
    script_tools: tuple[Tool, ...] = ()

    def render(self, args: str) -> str:
        """{{args}} 占位符替换；无占位/无参原样返回。"""
        return self.body.replace("{{args}}", args)


class ScriptTool(Tool):
    """目录型 skill 的专属工具：JSON schema 声明 + Python 脚本 subprocess 执行。

    stdin 收 JSON 参数 → stdout 为结果文本；非零退出码 = is_error。
    """

    read_only = False
    may_change_workspace = True
    params_model = None              # schema 由 .json 声明，不走 pydantic
    sandbox_path_param = None        # 脚本行为不可静态判定路径

    def __init__(
        self, name: str, description: str, schema: dict, script: Path
    ) -> None:
        self.name = name
        self.description = description
        self._schema = schema
        self._script = script

    @property
    def parameters(self) -> dict:
        return self._schema

    async def run(self, ctx: ToolContext, **kwargs: Any) -> ToolResult:
        try:
            result = await run_process(
                [sys.executable, str(self._script)], ctx.cwd, self.timeout,
                isolated=command_sandbox_enabled(), data=json.dumps(kwargs).encode(),
            )
        except (asyncio.TimeoutError, TimeoutError):
            return ToolResult(
                f"脚本执行超时（{self.timeout:.0f}s）", is_error=True, executed=True,
            )
        if result.exit_code != 0:
            tail = result.stderr[-500:]
            return ToolResult(
                f"脚本退出码 {result.exit_code}: {tail}", is_error=True, executed=True,
            )
        return ToolResult(result.stdout)
