"""SubAgent 执行：定义式/Fork 两种形态装配 + 跑到底归集。

隔离：Conversation / PermissionEngine / ToolContext / usage 每子 Agent 新建。
共享：provider（model 覆盖才另建）/ HookEngine / rules 对象 / cwd /
      permission_ask 主通道 / emit。
"""

from __future__ import annotations

import asyncio
import dataclasses
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable

from mewcode.agent.events import (
    AgentDone,
    AgentError,
    TextOut,
    ToolCallStart,
    UsageOut,
)
from mewcode.agent.loop import AgentLoop
from mewcode.conversation import Conversation, align_seed
from mewcode.memory.session import truncate_dangling
from mewcode.permission.engine import PermissionEngine
from mewcode.providers.base import Message, TextBlock
from mewcode.subagent.model import MODEL_TIERS, AgentRole
from mewcode.sysprompt import build_system
from mewcode.sysprompt.modules import PromptModule
from mewcode.tools.base import ToolContext

if TYPE_CHECKING:
    from mewcode.config import Config
    from mewcode.hooks.engine import HookEngine
    from mewcode.permission.rules import RuleSet
    from mewcode.providers.base import Provider
    from mewcode.tools.registry import ToolRegistry

FORK_BOILERPLATE = "<fork_boilerplate>"
# 定义式子 Agent 全局禁表：防无限委派与 Skill 套娃
ROLE_DENY = frozenset({"agent", "skill"})
# Fork 只摘 skill（agent 工具保留在列表，由 subagent_kind 调用层拦截）
FORK_DENY = frozenset({"skill"})

Emit = Callable[[str], None]


@dataclass
class RunnerDeps:
    """子 Agent 运行所需的外部依赖（由 app 装配注入）。"""

    registry: "ToolRegistry"
    config: "Config"
    provider: "Provider"                                   # 主 provider
    provider_factory: Callable[["Config"], "Provider"]
    rules: "RuleSet"                    # 共享规则对象（p 批准不浪费）
    permission_ask: "Callable | None"   # 主通道 ask 工厂
    hooks: "HookEngine | None"
    emit: Emit                          # 输出（已含前缀渲染）
    parent_ctx: ToolContext             # 主 agent 的 ctx（fork 继承源）
    parent_conv: Conversation           # 主对话（fork 种子源）
    extra_modules: Callable[[], list[PromptModule]] = list  # 父 extra 装配


@dataclass
class SubAgentHandle:
    """可复活子 Agent 句柄：后台任务与 send_message 共用的运行时载体。"""

    name: str                 # 角色名或 "fork"
    kind: str                 # "role" | "fork"
    conv: Conversation
    ctx: ToolContext
    deps: RunnerDeps
    role: AgentRole | None
    provider: "Provider"
    system: list
    specs: list
    max_iterations: int
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    tool_count: int = 0


def _resolve_model(role: AgentRole, deps: RunnerDeps) -> str | None:
    """角色 model → 实际模型名；None = 继承主 provider。"""
    m = role.model
    if m == "inherit":
        return None
    if m in MODEL_TIERS:
        hit = deps.config.model_tiers.get(m)
        if hit:
            return hit
        deps.emit(f"[subagent] 档位 {m} 未配置 model_tiers，回退 inherit")
        return None
    return m  # 字面模型名直传


def _wrap_ask(name: str, deps: RunnerDeps):
    """子 Agent 权限确认包装：弹窗前标注来源，复用主通道（串行锁）。"""
    ask = deps.permission_ask
    if ask is None:
        return None

    def wrapped(tool: str, detail: str):
        deps.emit(f"[来自 SubAgent {name}] 等待审批")
        return ask(tool, detail)

    return wrapped


def _sub_ctx(
    name: str, kind: str, mode: str,
    allowed: frozenset[str], deps: RunnerDeps,
    fork_marker: bool = False,
) -> ToolContext:
    perm = PermissionEngine(deps.parent_ctx.cwd, mode=mode)  # type: ignore[arg-type]
    perm.rules = deps.rules  # 共享规则对象：用户 p 批准跨 agent 生效
    return ToolContext(
        cwd=deps.parent_ctx.cwd,
        permission=perm,
        permission_ask=_wrap_ask(name, deps),
        allowed_tools=allowed,
        hooks=deps.hooks,
        subagent_kind=kind,
        fork_marker=fork_marker,
        subagent_active=deps.parent_ctx.subagent_active,
        detach_event=deps.parent_ctx.detach_event,
    )


def _specs_for(deps: RunnerDeps, allowed: frozenset[str]) -> list:
    return [s for s in deps.registry.specs() if s.name in allowed]


def launch_role(role: AgentRole, prompt: str, deps: RunnerDeps) -> SubAgentHandle:
    """定义式：空白对话 + 角色系统提示 + 多层工具过滤。"""
    conv = Conversation()
    conv.add("user", prompt)

    names = {s.name for s in deps.registry.specs()} - ROLE_DENY
    if role.tools:
        names &= set(role.tools)
    names -= set(role.disallowed)
    allowed = frozenset(names)

    model = _resolve_model(role, deps)
    if model is None:
        provider, cfg = deps.provider, deps.config
    else:
        cfg = dataclasses.replace(deps.config, model=model)
        provider = deps.provider_factory(cfg)

    system = build_system(
        cfg,
        extra_modules=[PromptModule(
            f"agent:{role.name}", role.system_prompt, cache=False
        )],
    )
    return SubAgentHandle(
        name=role.name, kind="role", conv=conv,
        ctx=_sub_ctx(role.name, "role", role.permission_mode, allowed, deps),
        deps=deps, role=role, provider=provider, system=system,
        specs=_specs_for(deps, allowed),
        max_iterations=role.max_turns or deps.config.max_iterations,
    )


def launch_fork(
    prompt: str,
    deps: RunnerDeps,
    *,
    seed: "list[Message] | None" = None,
    extra_modules: "list[PromptModule] | None" = None,
    first_user_prefix: str = "",
    mark: bool = True,
    allowed: "frozenset[str] | None" = None,
    provider: "Provider | None" = None,
) -> SubAgentHandle:
    """Fork 式：继承父历史（对齐+截断）+ 父 system 装配 → 前缀命中缓存。

    seed 缺省 = 父 conv 全部历史；skill fork 传自定义种子/allowed/provider
    复用本底座（AC17）。
    """
    parent_msgs = (
        seed if seed is not None
        else align_seed(list(deps.parent_conv.messages),
                        len(deps.parent_conv.messages))
    )
    seed_msgs, _ = truncate_dangling(list(parent_msgs))

    conv = Conversation()
    if seed_msgs:
        first = seed_msgs[0]
        # 首条 user 注 boilerplate（AC4 标记 + AC19 兜底锚点）
        marker = first_user_prefix or FORK_BOILERPLATE
        if isinstance(first.content, str):
            seed_msgs[0] = Message("user", f"{marker}\n{first.content}")
        else:
            seed_msgs[0] = Message(
                "user", [TextBlock(marker), *first.content]
            )
        conv.replace_range(0, 0, seed_msgs)
        conv.add("user", prompt)
    else:
        conv.add("user", f"{first_user_prefix or FORK_BOILERPLATE}\n{prompt}")

    if allowed is None:
        parent_allowed = deps.parent_ctx.allowed_tools
        base = (
            set(parent_allowed)
            if parent_allowed is not None
            else {s.name for s in deps.registry.specs()}
        )
        allowed = frozenset(base - FORK_DENY)
    else:
        allowed = frozenset(set(allowed) - FORK_DENY)

    system = build_system(
        deps.config,
        extra_modules=[*deps.extra_modules(), *(extra_modules or [])],
    )
    return SubAgentHandle(
        name="fork", kind="fork", conv=conv,
        ctx=_sub_ctx("fork", "fork", "default", allowed, deps, fork_marker=mark),
        deps=deps, role=None,
        provider=provider or deps.provider, system=system,
        specs=_specs_for(deps, allowed),
        max_iterations=deps.config.max_iterations,
    )


async def run_once(handle: SubAgentHandle) -> tuple[str, dict]:
    """跑到底归集：(终复文本, usage)。异常转文本不抛出。"""
    usage: dict[str, int] = {"input": 0, "output": 0, "cache_read": 0}
    parts: list[str] = []
    loop = AgentLoop(
        handle.provider, handle.deps.registry, handle.ctx,
        max_iterations=handle.max_iterations,
    )
    async with handle.lock:
        try:
            async for ev in loop.run(
                handle.conv, system=handle.system, tools=handle.specs
            ):
                if isinstance(ev, TextOut):
                    parts.append(ev.text)
                elif isinstance(ev, ToolCallStart):
                    handle.tool_count += 1
                elif isinstance(ev, UsageOut) and ev.usage:
                    u = ev.usage
                    usage["input"] += int(u.get("input_tokens") or 0)
                    usage["output"] += int(u.get("output_tokens") or 0)
                    usage["cache_read"] += int(
                        u.get("cache_read_input_tokens") or 0
                    )
                elif isinstance(ev, AgentError):
                    return f"子 Agent 出错: {ev.message}", usage
                elif isinstance(ev, AgentDone):
                    break
        except Exception as e:  # AC20：子 agent 崩溃不传染主流程
            return f"子 Agent 异常: {e}", usage
    return "".join(parts).strip() or "(无输出)", usage
