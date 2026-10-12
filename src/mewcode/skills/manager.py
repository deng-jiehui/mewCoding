"""SkillManager：激活态、白名单计算、fork 执行、热更新。

持有主对话引用（fork 种子源）与 ToolRegistry（专属工具注册/摘除）。
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from mewcode.agent.events import AgentError, TextOut
from mewcode.agent.loop import AgentLoop
from mewcode.conversation import Conversation
from mewcode.providers.base import Message, ToolResultBlock
from mewcode.skills.loader import load_body, parse_stub
from mewcode.skills.model import Skill, SkillParseError, SkillStub
from mewcode.sysprompt import build_system

if TYPE_CHECKING:
    from mewcode.config import Config
    from mewcode.providers.base import Provider
    from mewcode.tools.base import ToolContext
    from mewcode.tools.registry import ToolRegistry

SKILL_TOOL_NAME = "skill"


def _is_plain_user(m: Message) -> bool:
    """普通 user 文本消息（非 tool_result 载荷）。"""
    if m.role != "user":
        return False
    if isinstance(m.content, list):
        return not any(isinstance(b, ToolResultBlock) for b in m.content)
    return True


def _align_seed(msgs: list[Message], n: int) -> list[Message]:
    """末 N 条向前扩展到干净边界：切片首条须为普通 user 文本。

    防悬空 tool_result（assistant tool_use 被切掉）与首条非 user。
    """
    if n <= 0 or not msgs:
        return []
    seed = list(msgs[-n:])
    i = len(msgs) - len(seed)
    while i > 0 and not _is_plain_user(seed[0]):
        i -= 1
        seed.insert(0, msgs[i])
    return seed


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
        self, name: str, args: str = ""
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
        """独立对话跑完回流终复文本。异常一律转文本不抛出。"""
        stub = skill.stub
        cfg = self._config
        if stub.model:
            cfg = dataclasses.replace(cfg, model=stub.model)
        try:
            provider = self._provider_factory(cfg)
        except Exception as e:
            return f"fork provider 创建失败: {e}"

        # 种子：边界对齐的末 history 条 + 渲染 SOP 为 user 消息
        sub = Conversation()
        sub.replace_range(
            0, 0, _align_seed(list(self._conv.messages), stub.history)
        )
        sub.add("user", skill.render(args))

        # 白名单 ∪ 专属工具，skill 工具刻意排除（禁嵌套）；
        # 无白名单时扩成全集再剔除 skill，allowed 永不 None
        allowed = set(stub.tools) | {t.name for t in skill.script_tools}
        if not allowed:
            allowed = {s.name for s in self._reg.specs()}
        allowed -= {SKILL_TOOL_NAME}
        allowed_frozen = frozenset(allowed)
        sub_ctx = dataclasses.replace(ctx, allowed_tools=allowed_frozen)
        specs = [
            s for s in self._reg.specs()
            if s.name != SKILL_TOOL_NAME
            and (allowed_frozen is None or s.name in allowed_frozen)
        ]

        loop = AgentLoop(
            provider, self._reg, sub_ctx,
            max_iterations=self._config.max_iterations,
        )
        parts: list[str] = []
        try:
            async for ev in loop.run(
                sub, system=build_system(cfg), tools=specs
            ):
                if isinstance(ev, TextOut):
                    parts.append(ev.text)
                elif isinstance(ev, AgentError):
                    return f"fork 执行出错: {ev.message}"
        except Exception as e:
            return f"fork 执行失败: {e}"
        return "".join(parts).strip() or "(无输出)"
