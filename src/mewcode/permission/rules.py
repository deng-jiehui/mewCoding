"""规则引擎：tool(pattern) 语法 + 四层优先级求值。

层顺序（高→低）：session 内存 → local .mewcode/rules.local.yaml
→ project .mewcode/rules.yaml → user ~/.mewcode/rules.yaml。
逐层逐条查，首个命中即返回，不做跨层 merge。
"""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import yaml

TIERS = ("session", "local", "project", "user")

_RULE_RE = re.compile(r"^\s*([\w.\-]+)\s*\((.*)\)\s*$")

Verdict_str = Literal["allow", "deny"]


class RuleSyntaxError(ValueError):
    pass


def _glob_re(pattern: str) -> re.Pattern:
    """路径 glob → 正则：* 不跨 /，** 跨目录，? 单字符。"""
    i, out = 0, []
    while i < len(pattern):
        c = pattern[i]
        if c == "*":
            if pattern[i : i + 2] == "**":
                out.append(".*")
                i += 2
            else:
                out.append("[^/]*")
                i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        elif c == "[":
            j = pattern.find("]", i + 1)
            if j == -1:
                out.append(re.escape(c))
                i += 1
            else:
                out.append(pattern[i : j + 1])
                i = j + 1
        else:
            out.append(re.escape(c))
            i += 1
    return re.compile("^" + "".join(out) + "$")


@dataclass(frozen=True)
class Rule:
    verdict: Verdict_str
    tool: str
    pattern: str
    source: str = ""

    @classmethod
    def parse(cls, verdict: str, expr: str, source: str = "") -> "Rule":
        m = _RULE_RE.match(expr)
        if not m:
            raise RuleSyntaxError(f"规则语法错误: {expr!r}（应为 工具名(模式)）")
        if verdict not in ("allow", "deny"):
            raise RuleSyntaxError(f"规则结果只能是 allow/deny: {expr!r}")
        tool, pattern = m.group(1), m.group(2).strip()
        if not tool:
            raise RuleSyntaxError(f"工具名为空: {expr!r}")
        return cls(verdict, tool, pattern, source)  # type: ignore[arg-type]

    def matches(
        self, tool_name: str, arg_value: str | None, path_style: bool = False
    ) -> bool:
        if self.tool != tool_name and self.tool != "*":
            return False
        if self.pattern in ("*", ""):
            return True
        if arg_value is None:
            return False
        val = arg_value.replace("\\", "/")
        pat = self.pattern.replace("\\", "/")
        if path_style:
            return bool(_glob_re(pat).match(val))
        return fnmatch.fnmatchcase(val, pat)


class RuleSet:
    """分层规则集：tiers 从高优先级到低优先级。"""

    def __init__(self) -> None:
        self._tiers: dict[str, list[Rule]] = {t: [] for t in TIERS}

    def add_session(self, rule: Rule) -> None:
        self._tiers["session"].append(rule)

    def clear_session(self) -> None:
        self._tiers["session"].clear()

    def load_file(self, path: Path, source: str) -> list[str]:
        """加载一层规则文件；失败不 raise，收 warnings。"""
        warnings: list[str] = []
        if not path.exists():
            return warnings
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as e:
            return [f"{path}: YAML 解析失败: {e}"]
        items = (data or {}).get("rules") or []
        for i, item in enumerate(items):
            try:
                if not isinstance(item, dict) or len(item) != 1:
                    raise RuleSyntaxError("每条规则应为单键 allow/deny")
                verdict, expr = next(iter(item.items()))
                self._tiers[source].append(Rule.parse(verdict, str(expr), source))
            except RuleSyntaxError as e:
                warnings.append(f"{path}:{i + 1}: {e}")
        return warnings

    def decide(
        self,
        tool_name: str,
        arg_value: str | None,
        path_style: bool = False,
    ) -> tuple[str, str] | None:
        """逐层逐条查，首个命中返回 (verdict, 来源描述)；全落空返回 None。"""
        for tier in TIERS:
            for r in self._tiers[tier]:
                if r.matches(tool_name, arg_value, path_style):
                    return (
                        r.verdict,
                        f"{r.source}规则 {r.tool}({r.pattern})",
                    )
        return None
