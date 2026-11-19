"""工具注册中心：登记、查找、统一执行入口（校验/权限/超时/异常兜底/截断）。"""

from __future__ import annotations

import asyncio
import logging

from pydantic import ValidationError

from mewcode.providers.base import ToolSpec
from mewcode.tools.base import (
    Tool, ToolContext, ToolExecution, ToolResult, current_execution,
)

# 工具输出统一截断上限（spec §5）
MAX_LINES = 2000
MAX_BYTES = 30 * 1024


def truncate(text: str, max_lines: int = MAX_LINES, max_bytes: int = MAX_BYTES) -> str:
    """超长输出截断：先按行数、再按字节；截断后追加标注让模型知晓没看全。"""
    marks: list[str] = []
    out = text
    lines = text.splitlines()
    if len(lines) > max_lines:
        out = "\n".join(lines[:max_lines])
        marks.append(f"超过 {max_lines} 行")
    encoded = out.encode("utf-8", errors="replace")
    if len(encoded) > max_bytes:
        out = encoded[:max_bytes].decode("utf-8", errors="replace")
        marks.append(f"超过 {max_bytes // 1024}KB")
    if marks:
        out += f"\n… [输出已截断：{'，'.join(marks)}，剩余内容未返回]"
    return out


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    def unregister(self, name: str) -> None:
        """摘除工具（Skill 专属工具随 /clear 注销）。"""
        self._tools.pop(name, None)

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def specs(self, read_only_only: bool = False) -> list[ToolSpec]:
        """工具描述列表（保注册顺序）。read_only_only=True 只导出只读工具（Plan Mode）。"""
        return [
            t.spec()
            for t in self._tools.values()
            if not read_only_only or t.read_only
        ]

    def specs_filtered(
        self, read_only_only: bool = False,
        allowed: "frozenset[str] | None" = None,
    ) -> list[ToolSpec]:
        """specs ∩ 白名单：模型只见允许的工具（execute 侧另有硬拦兜底）。"""
        specs = self.specs(read_only_only)
        if allowed is None:
            return specs
        return [
            s for s in specs
            if s.name in allowed or self._tools[s.name].is_system_tool
        ]

    def is_read_only(self, name: str) -> bool:
        """分批判定；未知工具返回 False（按非只读串行处理）。"""
        tool = self._tools.get(name)
        return bool(tool and tool.read_only)

    @staticmethod
    def _fmt_errors(e: ValidationError) -> str:
        """pydantic 错误压成单行可读的字段级提示。"""
        return "; ".join(
            f"{'.'.join(map(str, err['loc']))}: {err['msg']}" for err in e.errors()
        )

    async def execute(
        self, ctx: ToolContext, name: str, arguments: dict, *,
        preserve_raw: bool = False,
        call_id: str | None = None,
    ) -> ToolResult:
        execution = ToolExecution(
            ctx, name, arguments or {}, call_id, self.get(name),
        )
        token = current_execution.set(execution)
        self._notify(ctx, "begin", execution)
        try:
            execution.result = await self._execute(
                ctx, name, arguments, preserve_raw=preserve_raw,
                execution=execution,
            )
            return execution.result
        except asyncio.CancelledError:
            execution.cancelled = True
            raise
        finally:
            self._notify(ctx, "finish", execution)
            current_execution.reset(token)

    @staticmethod
    def _notify(ctx, phase, execution):
        for observer in tuple(ctx.tool_observers):
            try:
                observer(phase, execution)
            except Exception:
                logging.getLogger(__name__).exception("工具观察记录失败")

    async def _execute(
        self, ctx, name, arguments, *, preserve_raw=False, execution,
    ) -> ToolResult:
        """统一执行入口：任何失败都包装成 ToolResult(is_error=True) 回灌给模型。"""
        tool = self.get(name)
        if tool is None:
            known = ", ".join(sorted(self._tools)) or "（无）"
            return ToolResult(f"未知工具: {name}。可用工具: {known}", is_error=True)

        # Skill 白名单硬拦：skill 工具在 allowed 集里故不拦；
        # fork 集刻意不含 skill → 禁嵌套
        if (
            ctx.allowed_tools is not None
            and name not in ctx.allowed_tools
            and not tool.is_system_tool
        ):
            return ToolResult(
                f"工具不在当前 Skill 白名单: {name}", is_error=True
            )

        if tool.params_model is None:
            # 远端 schema 工具（MCP）：跳过本地校验，原始参数直传
            args = None
            raw = arguments or {}
        else:
            try:
                args = tool.params_model.model_validate(arguments or {})
            except ValidationError as e:
                return ToolResult(
                    f"参数校验失败: {self._fmt_errors(e)}", is_error=True
                )
            raw = args.model_dump()

        # plan 模式只读硬拦（先于权限管线，参数已校验才有值可查）
        if ctx.allow_read_only and not tool.read_only:
            return ToolResult(
                f"计划模式下不允许执行非只读工具: {name}", is_error=True
            )

        # Hook tool_pre：参数校验后、权限前——被拦不浪费确认弹窗
        if ctx.hooks is not None:
            deny = await ctx.hooks.tool_pre(
                name, raw, tool.rule_arg(raw)
            )
            if deny is not None:
                return ToolResult(f"hook 拦截: {deny}", is_error=True)

        # 权限管线：黑名单 → 沙箱 → 规则 → 模式 → 人在回路
        if ctx.permission is not None:
            verdict = await ctx.permission.decide(
                tool, raw, ctx.permission_ask,
                read_roots=ctx.read_roots.values(),
            )
            if verdict.action == "deny":
                return ToolResult(f"权限拒绝: {verdict.reason}", is_error=True)

        try:
            execution.arguments = raw
            execution.started = True
            self._notify(ctx, "start", execution)
            call = (
                tool.run(ctx, arguments=raw)
                if tool.params_model is None
                else tool.run(ctx, **raw)
            )
            result = await asyncio.wait_for(call, timeout=tool.timeout)
        except (asyncio.TimeoutError, TimeoutError):
            return ToolResult(f"执行超时（{tool.timeout:.0f}s）", is_error=True)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 —— 兜底包装回灌，不向上抛
            return ToolResult(f"{type(e).__name__}: {e}", is_error=True)

        # Hook tool_post：拿到结果后触发（观察/日志/注入，engine 内部隔离）
        if ctx.hooks is not None:
            await ctx.hooks.fire("tool_post", {
                "tool": name,
                "arg": tool.rule_arg(raw) or "",
                "args": raw,
                "result": result.content[:4000],
                "is_error": result.is_error,
            })
        original = result.content
        result.content = truncate(original)
        if preserve_raw and result.content != original:
            result.raw_content = original
        return result
