"""SkillManager：激活态、白名单计算、fork 执行、热更新。

持有主对话引用（fork 种子源）与 ToolRegistry（专属工具注册/摘除）。
"""

from __future__ import annotations

import dataclasses
import json
from html import escape
from pathlib import Path
from typing import TYPE_CHECKING, Callable
from uuid import uuid4

from mewcode.conversation import Conversation, align_seed
from mewcode.permission.rules import RuleSet
from mewcode.skills.loader import load_body, parse_stub
from mewcode.skills.model import Skill, SkillParseError, SkillStub
from mewcode.skills.preparation import prepare_context
from mewcode.skills.tracking import SkillUsageTracker
from mewcode.skills.version import digest
from mewcode.subagent.runner import RunnerDeps, launch_fork, run_once

if TYPE_CHECKING:
    from mewcode.config import Config
    from mewcode.providers.base import Provider
    from mewcode.tools.base import ToolContext
    from mewcode.tools.registry import ToolRegistry

SKILL_TOOL_NAME = "skill"


class SkillManager:
    def __init__(
        self,
        registry: "ToolRegistry",
        config: "Config",
        provider_factory: Callable[["Config"], "Provider"],
        conv: Conversation,
        index: dict[str, SkillStub],
        errors: list[str],
        known_tools: set[str],
    ) -> None:
        self._reg = registry
        self._config = config
        self._provider_factory = provider_factory
        self._conv = conv
        self.index = index                    # name -> stub（可用集）
        self.errors = errors                  # 扫描期错误（启动 warn）
        self._known = known_tools
        self._active: dict[str, tuple[Skill, str]] = {}   # name -> (skill, args)
        self._active_cwds: dict[str, Path | None] = {}
        self._reference_scopes: list[dict[str, Path]] = []
        self._usage = SkillUsageTracker(
            conv, lambda: [skill for skill, _ in self._active.values()
                           if skill.stub.mode == "shared"],
        )

    def _bind_references(self, skill: Skill, ctx: "ToolContext") -> None:
        """只授予当前 Skill 的参考目录，目录外链接不扩大范围。"""
        key = f"skill:{skill.stub.name}"
        ctx.read_roots.pop(key, None)
        root = skill.stub.source.parent.resolve()
        references = (root / "references").resolve()
        if references.is_dir() and references.is_relative_to(root):
            ctx.read_roots[key] = references
            if not any(
                scope is ctx.read_roots for scope in self._reference_scopes
            ):
                self._reference_scopes.append(ctx.read_roots)

    # ---- 激活 ----

    async def activate(
        self, name: str, args: str = "", *, ctx: "ToolContext | None" = None,
        origin: str = "internal",
        refresh: bool = True,
    ) -> tuple[Skill | None, str]:
        """stage2 加载 + 专属工具注册 + 记 active。返回 (skill, 消息)。"""
        if ctx is not None and self._usage not in ctx.tool_observers:
            ctx.tool_observers.append(self._usage)
        skill, message = await self._activate(
            name, args, ctx=ctx, origin=origin, refresh=refresh,
        )
        if skill is None:
            self._usage.record(
                None, "activation", name=name.strip().lower(),
                origin=origin, arguments=args, status="failed", error=message,
            )
        return skill, message

    async def _activate(self, name, args, *, ctx, origin, refresh):
        name = name.strip().lower()
        stub = self.index.get(name)
        if stub is None:
            avail = ", ".join(sorted(self.index)) or "（无）"
            return None, f"未知 skill: {name}。可用: {avail}"

        # 显式激活重新读取 frontmatter；不能只依赖 mtime，避免同时间戳更新漏记。
        try:
            stub.source.stat()
        except OSError:
            self.index.pop(name, None)
            self._remove_active(name)
            return None, f"skill {name} 源文件已不存在"
        try:
            stub = parse_stub(stub.source, stub.layer, self._known)
        except (SkillParseError, OSError) as e:
            return None, f"skill {name} 重新解析失败: {e}"
        self.index[name] = stub

        try:
            skill = load_body(stub)
        except (SkillParseError, OSError, json.JSONDecodeError) as e:
            return None, f"skill {name} 加载失败: {e}"

        cwd = ctx.cwd.resolve() if ctx is not None else None
        active = self._active.get(name)
        if not refresh and stub.mode == "shared" and active is not None:
            previous, previous_args = active
            if (
                previous.stub.mode == "shared"
                and previous_args == args
                and previous.content_hash == skill.content_hash
                and previous.stub.source.resolve() == stub.source.resolve()
                and self._active_cwds.get(name) == cwd
            ):
                if ctx is not None:
                    self._bind_references(previous, ctx)
                self._usage.record(
                    previous, "activation", origin=origin, arguments=args,
                    status="reused", layer=stub.layer, mode=stub.mode,
                )
                return previous, f"skill {name} 已激活；复用现有准备快照"

        skill = dataclasses.replace(skill, activation_id=uuid4().hex)
        self._usage.record(
            skill, "activation", origin=origin, arguments=args,
            status="loaded", layer=stub.layer, mode=stub.mode,
        )
        with self._usage.preparing(skill):
            prepared = await prepare_context(stub, ctx, self._reg)
        skill = dataclasses.replace(skill, prepared_context=prepared)
        if prepared is not None:
            from mewcode.tools.base import current_execution

            execution = current_execution.get()
            result_ref = {"activation_id": skill.activation_id}
            details = {}
            if execution is not None and execution.call_id is not None:
                result_ref["call_id"] = execution.call_id
            else:
                # 斜杠/内部激活没有外层工具结果，只在原 JSONL 保存这一份快照。
                details["snapshot"] = prepared
            self._usage.record(
                skill, "preparation", result_ref=result_ref,
                status=("available" if 'status="available"' in prepared
                        else "unavailable"),
                result_sha256=digest(prepared.encode("utf-8")), **details,
            )
        # 同名重新激活先撤销旧实例，避免旧版本专属工具残留。
        if name in self._active:
            self._remove_active(name)
        for t in skill.script_tools:
            self._reg.register(t)
        self._active[name] = (skill, args)
        self._active_cwds[name] = cwd
        if ctx is not None and skill.stub.mode == "shared":
            self._bind_references(skill, ctx)
        return skill, f"skill {name} 已激活"

    def rendered_sops(self) -> str | None:
        """全部 active skill 的渲染后 SOP（激活序拼接），无 active → None。"""
        parts = []
        for skill, args in self._active.values():
            rendered = skill.render(args)
            if skill.stub.mode == "shared":
                rendered = (
                    f'<active-skill name="{escape(skill.stub.name, quote=True)}" '
                    'status="active">\n'
                    "此 Skill 已激活，可直接执行，无需再次激活。"
                    "准备快照对应激活时的观察；需要刷新时调用 skill，"
                    "保持原 name 和 args，并设置 refresh=true。\n"
                    f"{rendered}</active-skill>"
                )
            parts.append(rendered)
        return "\n\n".join(parts) or None

    def allowed(self) -> "frozenset[str] | None":
        """生效白名单：各 active 白名单之并集 ∪ 专属工具 ∪ {skill}。

        全部 active skill 都无 tools 字段 → None（不收窄）。
        """
        whitelists = [
            set(s.stub.tools) for s, _ in self._active.values()
            if s.stub.tools
        ]
        if not whitelists:
            return None
        out = set().union(*whitelists)
        out.update(
            t.name
            for s, _ in self._active.values()
            for t in s.script_tools
        )
        out.add(SKILL_TOOL_NAME)  # 激活入口恒在，不被白名单锁死
        return frozenset(out)

    def active_names(self) -> set[str]:
        return set(self._active)

    def _remove_active(self, name: str) -> Skill | None:
        """仅释放当前实例拥有的资源；同名工具回退到最近的活跃实例。"""
        active = self._active.pop(name, None)
        self._active_cwds.pop(name, None)
        if active is None:
            return None
        skill, _ = active
        for scope in self._reference_scopes:
            scope.pop(f"skill:{name}", None)
        for tool in skill.script_tools:
            if self._reg.get(tool.name) is not tool:
                continue
            replacement = None
            for other, _ in reversed(list(self._active.values())):
                for candidate in other.script_tools:
                    if candidate.name == tool.name:
                        replacement = candidate
                        break
                if replacement is not None:
                    break
            if replacement is None:
                self._reg.unregister(tool.name)
            else:
                self._reg.register(replacement)
        return skill

    def deactivate(self, name: str) -> tuple[bool, str]:
        """退出单项；历史记录保留，其他 Skill 的工具与参考授权不变。"""
        name = name.strip().lower()
        skill = self._remove_active(name)
        if skill is None:
            return False, f"skill {name} 未激活，无需退出"
        self._usage.record(skill, "deactivate", status="deactivated")
        return True, f"skill {name} 已退出；历史消息与证据保留"

    def clear_active(self) -> None:
        """/clear 联动：清 active + 专属工具从 registry 摘除。"""
        for name, (skill, _) in list(self._active.items()):
            self._usage.record(skill, "clear", status="cleared")
            self._remove_active(name)
        self._reference_scopes.clear()

    def index_text(self) -> str:
        """`# 可用 Skills` 模块文本（名字+说明，不含正文）。"""
        if not self.index:
            return ""
        lines = [
            f"- /{s.name}: {s.desc}"
            for s in sorted(self.index.values(), key=lambda s: s.name)
        ]
        return "# 可用 Skills\n" + "\n".join(lines)

    # ---- fork 执行 ----

    async def run_fork(
        self, skill: Skill, args: str, ctx: "ToolContext"
    ) -> str:
        """独立对话跑完回流终复文本——SubAgent launch_fork 底座（AC17）。"""
        stub = skill.stub
        cfg = self._config
        if stub.model:
            cfg = dataclasses.replace(cfg, model=stub.model)
        try:
            provider = self._provider_factory(cfg)
        except Exception as e:
            self._usage.record(skill, "fork", status="failed", error=str(e))
            return f"fork provider 创建失败: {e}"

        # 白名单 ∪ 专属工具；launch_fork 内部再剔 FORK_DENY（禁 skill 嵌套）
        allowed = set(stub.tools) | {t.name for t in skill.script_tools}
        if not allowed:
            allowed = {s.name for s in self._reg.specs()}

        deps = RunnerDeps(
            registry=self._reg, config=cfg, provider=provider,
            provider_factory=self._provider_factory,
            rules=(
                ctx.permission.rules if ctx.permission else RuleSet()
            ),
            permission_ask=ctx.permission_ask, hooks=ctx.hooks,
            emit=lambda s: None,
            parent_ctx=ctx, parent_conv=self._conv,
        )
        handle = launch_fork(
            skill.render(args), deps,
            seed=align_seed(list(self._conv.messages), stub.history),
            allowed=frozenset(allowed),
        )
        handle.task_kind = "skill"
        self._bind_references(skill, handle.ctx)
        parent_path = getattr(self._conv.listener, "path", None)
        child_path = getattr(handle.conv.listener, "path", None)
        fork_usage = SkillUsageTracker(
            handle.conv, lambda: [skill], agent_id=handle.agent_id,
        )
        fork_usage.parent_session_path = str(parent_path) if parent_path else None
        handle.ctx.tool_observers.append(fork_usage)
        self._usage.record(
            skill, "fork", status="started", agent_id=handle.agent_id,
            session_path=str(child_path) if child_path else None,
        )
        try:
            text, _ = await run_once(handle)
        finally:
            self._usage.record(
                skill, "fork", status=handle.status, agent_id=handle.agent_id,
                session_path=str(child_path) if child_path else None,
            )
            handle.ctx.tool_observers.remove(fork_usage)
            handle.ctx.read_roots.pop(f"skill:{stub.name}", None)
            self._reference_scopes = [
                scope for scope in self._reference_scopes
                if scope is not handle.ctx.read_roots
            ]
        refs = handle.state_tracker.state.evidence[-8:]
        if ctx.evidence_sources is None:
            ctx.evidence_sources = {}
        for ref in refs:
            ctx.evidence_sources[ref.id] = handle.state_tracker.evidence_store
        if refs:
            text += "\nevidence_ids: " + ", ".join(ref.id for ref in refs)
        return text
