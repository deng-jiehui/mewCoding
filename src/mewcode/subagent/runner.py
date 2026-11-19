"""SubAgent 执行：定义式/Fork 两种形态装配 + 跑到底归集。

隔离：Conversation / PermissionEngine / ToolContext / usage 每子 Agent 新建。
共享：provider（model 覆盖才另建）/ HookEngine / rules 对象 / cwd /
      permission_ask 主通道 / emit。
"""

from __future__ import annotations

import asyncio
import dataclasses
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from mewcode.agent.events import (
    AgentDone,
    AgentError,
    TextOut,
    ToolCallStart,
    UsageOut,
    Compacted,
    StateWarning,
)
from mewcode.agent.loop import AgentLoop
from mewcode.compaction import Compactor
from mewcode.context.runtime import StateTracker
from mewcode.conversation import Conversation, align_seed
from mewcode.memory.session import SessionStore, truncate_dangling
from mewcode.permission.engine import PermissionEngine
from mewcode.providers.base import Message, TextBlock
from mewcode.subagent.model import MODEL_TIERS, AgentRole
from mewcode.subagent.archive import directory, save_handle
from mewcode.sysprompt import build_system
from mewcode.sysprompt.env import build_env_block
from mewcode.sysprompt.modules import PromptModule
from mewcode.tools.base import ToolContext
from mewcode.tools.context import ReadEvidenceTool
from mewcode.tools.registry import ToolRegistry
from mewcode.worktree.names import agent_name

if TYPE_CHECKING:
    from mewcode.config import Config
    from mewcode.hooks.engine import HookEngine
    from mewcode.permission.rules import RuleSet
    from mewcode.providers.base import Provider
    from mewcode.tools.registry import ToolRegistry
    from mewcode.worktree.manager import WorktreeManager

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
    worktree_mgr: "WorktreeManager | None" = None  # None=无 git/未启用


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
    worktree: "Path | None" = None      # isolation: worktree 的目录
    agent_id: str = field(default_factory=lambda: "agent-" + uuid.uuid4().hex)
    task_id: str = ""
    parent_agent_id: str = "main"
    config: "Config | None" = None
    compactor: "Compactor | None" = None
    state_tracker: "StateTracker | None" = None
    session_store: "SessionStore | None" = None
    registry: "ToolRegistry | None" = None
    task_ref: str | None = None
    task_kind: str = "fork"
    title: str = ""
    status: str = "running"
    result: str | None = None
    error: str | None = None
    usage: dict = field(default_factory=dict)
    compression: dict = field(default_factory=dict)


def _attach_tools(handle: SubAgentHandle, allowed: frozenset[str]) -> None:
    """每句柄持有工具视图，保留共享工具实现但不放宽原白名单。"""
    registry = ToolRegistry()
    for spec in handle.deps.registry.specs():
        if spec.name not in allowed or spec.name == "read_evidence":
            continue
        tool = handle.deps.registry.get(spec.name)
        if tool is not None:
            registry.register(tool)
    registry.register(ReadEvidenceTool(handle.state_tracker.evidence_store))
    handle.registry = registry
    handle.ctx.allowed_tools = allowed | {"read_evidence"}
    handle.specs = registry.specs()


def _prepare(handle: SubAgentHandle, config) -> SubAgentHandle:
    """启动前完成独立运行状态、证据授权和消息存档装配。"""
    parent = handle.deps.parent_conv.listener
    parent_store = parent if isinstance(parent, SessionStore) else None
    parent_evidence = handle.deps.parent_ctx.evidence_store
    handle.task_id = (
        parent_store.session_id if parent_store and parent_store.session_id
        else parent_evidence.task_id if parent_evidence else uuid.uuid4().hex
    )
    handle.parent_agent_id = (
        parent_evidence.agent_id if parent_evidence else "main"
    )
    storage_root = (
        parent_store.path.parent.parent.parent
        if parent_store and parent_store.path else handle.deps.parent_ctx.cwd
    )
    handle.config = dataclasses.replace(config)
    handle.compactor = Compactor(
        handle.ctx.cwd, config.protocol,
        config.context_window, config.max_tokens,
    )
    handle.state_tracker = StateTracker(
        storage_root, handle.task_id, handle.agent_id,
    )
    handle.ctx.evidence_store = handle.state_tracker.evidence_store
    handle.ctx.evidence_sources = {}
    # Fork 只继承种子历史里实际出现的证据，不开放父任务的整个存储。
    from mewcode.providers.base import ReminderBlock, ToolResultBlock

    for message in handle.conv.messages:
        blocks = (message.content if isinstance(message.content, list)
                  else [TextBlock(message.content)])
        ids = set()
        for block in blocks:
            if isinstance(block, ToolResultBlock) and block.evidence_id:
                ids.add(block.evidence_id)
            text = (block.text if isinstance(block, (TextBlock, ReminderBlock))
                    else block.content if isinstance(block, ToolResultBlock)
                    else "")
            ids.update(re.findall(r"ev-[0-9a-f]{32}", text))
        for evidence_id in ids:
            source = (handle.deps.parent_ctx.evidence_sources or {}).get(
                evidence_id, parent_evidence,
            )
            if source is not None:
                handle.ctx.evidence_sources[evidence_id] = source
    _attach_tools(handle, handle.ctx.allowed_tools)
    handle.title = _last_prompt(handle.conv)[:60]
    handle.task_kind = handle.kind
    if config.session_persist and parent_store and parent_store.path:
        try:
            store = SessionStore(
                storage_root, directory=directory(parent_store),
                on_warning=handle.deps.emit,
            )
            store.new_session(session_id=handle.agent_id)
            store.bind(handle.conv)
            handle.conv.listener = store
            handle.session_store = store
            store.history_rebuilt()
            save_handle(handle)
        except (OSError, ValueError) as exc:
            handle.deps.emit(f"[subagent] 会话存档初始化失败：{exc}")
    return handle


def _last_prompt(conv: Conversation) -> str:
    content = conv.messages[-1].content
    if isinstance(content, str):
        return content.splitlines()[0] if content else ""
    return next((b.text for b in content if isinstance(b, TextBlock)), "")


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
    cwd: "Path | None" = None,
) -> ToolContext:
    root = cwd or deps.parent_ctx.cwd
    perm = PermissionEngine(root, mode=mode)  # type: ignore[arg-type]
    perm.rules = deps.rules  # 共享规则对象：用户 p 批准跨 agent 生效
    return ToolContext(
        cwd=root,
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


async def launch_role(
    role: AgentRole, prompt: str, deps: RunnerDeps
) -> SubAgentHandle:
    """定义式：空白对话 + 角色系统提示 + 多层工具过滤。

    role.isolation=="worktree"：自动 ensure 独立工作目录，子 ctx.cwd 指向它。
    worktree_mgr 为 None（非 git 仓库/降级）→ ValueError。
    """
    conv = Conversation()
    conv.add("user", prompt)

    wt: Path | None = None
    if role.isolation == "worktree":
        if deps.worktree_mgr is None:
            raise ValueError(
                "worktree 不可用（非 git 仓库或未初始化），"
                "无法运行 isolation: worktree 角色"
            )
        wt, err = await deps.worktree_mgr.ensure(
            agent_name(uuid.uuid4().hex)
        )
        if wt is None:
            raise ValueError(f"worktree 创建失败: {err}")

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

    extra = [PromptModule(
        f"agent:{role.name}", role.system_prompt, cache=False
    )]
    if wt is not None:
        # 注入隔离说明：wt 内 cwd/分支/汇合方式
        extra.append(PromptModule(
            "agent:isolation",
            f"# 隔离环境\n你在独立 git worktree 中工作：{wt}\n"
            f"分支 wt/{wt.name}，与主目录互不影响；文件操作都在此目录下进行。",
            cache=False,
        ))
    system = build_system(
        cfg,
        extra_modules=extra,
        env=build_env_block(wt, cfg) if wt is not None else None,
    )
    return _prepare(SubAgentHandle(
        name=role.name, kind="role", conv=conv,
        ctx=_sub_ctx(
            role.name, "role", role.permission_mode, allowed, deps,
            cwd=wt,
        ),
        deps=deps, role=role, provider=provider, system=system,
        specs=_specs_for(deps, allowed),
        max_iterations=role.max_turns or deps.config.max_iterations,
        worktree=wt,
    ), cfg)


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
    return _prepare(SubAgentHandle(
        name="fork", kind="fork", conv=conv,
        ctx=_sub_ctx(
            "fork", "fork", "default", allowed, deps, fork_marker=mark,
        ),
        deps=deps, role=None,
        provider=provider or deps.provider, system=system,
        specs=_specs_for(deps, allowed),
        max_iterations=deps.config.max_iterations,
    ), deps.config)


async def run_once(handle: SubAgentHandle) -> tuple[str, dict]:
    """跑到底归集：(终复文本, usage)。异常转文本不抛出。"""
    usage: dict[str, int] = {"input": 0, "output": 0, "cache_read": 0}
    parts: list[str] = []
    async with handle.lock:
        handle.status, handle.error, handle.result = "running", None, None
        summary_usage = dict(handle.compactor.summarizer.usage)
        loop = AgentLoop(
            handle.provider, handle.registry or handle.deps.registry,
            handle.ctx, max_iterations=handle.max_iterations,
            compactor=handle.compactor, state_tracker=handle.state_tracker,
        )
        save_handle(handle)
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
                elif isinstance(ev, Compacted):
                    if ev.kind in {"offload", "summary", "snip"}:
                        handle.compression[ev.kind] = (
                            handle.compression.get(ev.kind, 0) + 1
                        )
                    handle.deps.emit(f"[subagent {handle.name}] {ev.detail}")
                elif isinstance(ev, StateWarning):
                    handle.deps.emit(f"[subagent {handle.name}] {ev.message}")
                elif isinstance(ev, AgentError):
                    handle.error = f"子 Agent 出错: {ev.message}"
                elif isinstance(ev, AgentDone):
                    handle.status = {
                        "completed": "done", "cancelled": "cancelled",
                    }.get(ev.reason, "failed")
                    if handle.status == "failed" and not handle.error:
                        handle.error = f"子 Agent 未完成：{ev.reason}"
        except asyncio.CancelledError:
            handle.status = "cancelled"
            raise
        except Exception as e:  # AC20：子 agent 崩溃不传染主流程
            handle.status = "failed"
            handle.error = f"子 Agent 异常: {e}"
        finally:
            for key, value in handle.compactor.summarizer.usage.items():
                usage[key] += value - summary_usage.get(key, 0)
            for key, value in usage.items():
                handle.usage[key] = handle.usage.get(key, 0) + value
            handle.result = handle.error or "".join(parts).strip() or "(无输出)"
            save_handle(handle)
    return handle.result, usage
