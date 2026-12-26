"""SkillManager：激活态、白名单计算、fork 执行、热更新。

持有主对话引用（fork 种子源）与 ToolRegistry（专属工具注册/摘除）。
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from mewcode.conversation import Conversation, align_seed
from mewcode.permission.rules import RuleSet
from mewcode.skills.loader import load_body, parse_stub
from mewcode.skills.model import Skill, SkillParseError, SkillStub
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

    # ---- 激活 ----

    async def activate(
        self, name: str, args: str = "", *, allow_fork: bool = True
    ) -> tuple[Skill | None, str]:
        """stage2 加载 + 专属工具注册 + 记 active。返回 (skill, 消息)。"""
        name = name.strip().lower()
        stub = self.index.get(name)
        if stub is None:
            avail = ", ".join(sorted(self.index)) or "（无）"
            return None, f"未知 skill: {name}。可用: {avail}"

        # 热更新：mtime 变了重走 stage1（校验失败→本次激活失败）
        try:
            mtime = stub.source.stat().st_mtime
        except OSError:
            self.index.pop(name, None)
            self._active.pop(name, None)
            return None, f"skill {name} 源文件已不存在"
        if mtime != stub.mtime:
            try:
                stub = parse_stub(stub.source, stub.layer, self._known)
            except (SkillParseError, OSError) as e:
                return None, f"skill {name} 重新解析失败: {e}"
            self.index[name] = stub

        if stub.mode == "fork" and not allow_fork:
            return None, "本轮已限制额外委派，不能激活独立执行的技能"

        try:
            skill = load_body(stub)
        except (SkillParseError, OSError, json.JSONDecodeError) as e:
            return None, f"skill {name} 加载失败: {e}"

        for t in skill.script_tools:
            self._reg.register(t)
        self._active[name] = (skill, args)
        return skill, f"skill {name} 已激活"

    def rendered_sops(self) -> str | None:
        """全部 active skill 的渲染后 SOP（激活序拼接），无 active → None。"""
        parts = [s.render(a) for s, a in self._active.values()]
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

    def active_versions(self) -> dict[str, str]:
        """仅同来源、同正文、同工具边界的技能复用经验。"""
        from mewcode.evolution.adaptation import digest

        return {
            name: digest(repr((s.stub.layer, s.stub.mode, s.stub.tools, s.body)))
            for name, (s, _) in self._active.items() if s.stub.mode == "shared"
        }

    def active_names(self) -> set[str]:
        return set(self._active)

    def clear_active(self) -> None:
        """/clear 联动：清 active + 专属工具从 registry 摘除。"""
        for s, _ in self._active.values():
            for t in s.script_tools:
                self._reg.unregister(t.name)
        self._active.clear()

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
        return (await run_once(handle)).text
