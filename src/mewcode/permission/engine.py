"""权限引擎：五层管线判定工具调用是否放行。

管线：黑名单 → 沙箱 → 规则（会话>本地>项目>用户）→ 模式兜底 → 人在回路。
判定结果 Verdict：allow / deny（ask 在引擎内消化为 allow 或 deny）。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Literal

import yaml

from mewcode.permission.blacklist import check_command
from mewcode.permission.rules import Rule, RuleSet
from mewcode.permission.sandbox import check_path

PermissionMode = Literal["strict", "default", "permissive"]

# ask 通道：同步工厂返回单次 Future；UI 侧 set_result("y"|"a"|"p"|"n") 回传。
# 取消竞态下由 UI 兜底给 pending future 送 "n"（DENY_ONCE），保证不泄漏。
AskFn = Callable[[str, str], "asyncio.Future[str]"]


@dataclass(frozen=True)
class Verdict:
    action: Literal["allow", "deny"]
    reason: str = ""


def _arg_value(tool, arguments: dict) -> str | None:
    """规则匹配目标值：run_command 用 command，文件类用 path。"""
    if tool.name == "run_command":
        v = arguments.get("command")
    else:
        param = getattr(tool, "sandbox_path_param", None)
        v = arguments.get(param) if param else None
    return None if v is None else str(v)


class PermissionEngine:
    def __init__(self, cwd: Path, mode: PermissionMode = "default") -> None:
        self.cwd = Path(cwd)
        self.mode: PermissionMode = mode
        self.rules = RuleSet()
        self.warnings: list[str] = []

    def load_rules(
        self,
        *,
        user: Path | None = None,
        project: Path | None = None,
        local: Path | None = None,
    ) -> list[str]:
        """加载三层规则文件（会话层只在内存）。返回全部警告。"""
        for path, source in (
            (local, "local"),
            (project, "project"),
            (user, "user"),
        ):
            if path is not None:
                self.warnings += self.rules.load_file(path, source)
        return self.warnings

    async def decide(self, tool, arguments: dict, ask: AskFn | None) -> Verdict:
        name = tool.name

        # L1 黑名单（仅 run_command）
        if name == "run_command":
            reason = check_command(str(arguments.get("command") or ""))
            if reason:
                return Verdict("deny", f"黑名单: {reason}")

        # L2 路径沙箱（文件类工具）
        path_param = getattr(tool, "sandbox_path_param", None)
        if path_param:
            reason = check_path(arguments.get(path_param), self.cwd)
            if reason:
                return Verdict("deny", f"沙箱: {reason}")

        # L3 规则（首命中即返回）
        arg = _arg_value(tool, arguments)
        hit = self.rules.decide(name, arg, path_style=path_param is not None)
        if hit:
            return Verdict(hit[0], hit[1])

        # L4 模式兜底
        if self.mode == "strict":
            return Verdict("deny", "strict 模式：无任何规则命中")
        if self.mode == "permissive":
            return Verdict("allow")

        # L5 人在回路（default 模式）：ask 工厂产 Future，await 等 UI 答复
        if ask is None:
            return Verdict("deny", "需用户确认但无交互通道")
        detail = arg or name
        fut = ask(name, detail)
        choice = ((await fut) or "n").strip().lower()
        if choice == "y":
            return Verdict("allow", "用户本次放行")
        if choice in ("a", "p"):
            self.rules.add_session(Rule("allow", name, arg or "*", "session"))
            if choice == "p":
                self._persist(Rule("allow", name, arg or "*", "local"))
            return Verdict("allow", "用户放行")
        return Verdict("deny", "用户拒绝")

    def _persist(self, rule: Rule) -> None:
        """永久规则追加写 .mewcode/rules.local.yaml。"""
        path = self.cwd / ".mewcode" / "rules.local.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        data: dict = {"rules": []}
        if path.exists():
            try:
                data = yaml.safe_load(path.read_text(encoding="utf-8")) or data
            except yaml.YAMLError:
                pass  # 读坏了就从空规则重写，别崩
        data.setdefault("rules", []).append(
            {rule.verdict: f"{rule.tool}({rule.pattern})"}
        )
        path.write_text(
            yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
