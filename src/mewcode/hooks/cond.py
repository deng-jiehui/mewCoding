"""Hook 条件 DSL：原子编译与求值，复用权限规则的匹配器。

原子：tool(pat)/arg(pat)/arg:path(glob)/arg:re(rx)/text(pat)/text:re(rx)/!
逻辑：all 全真 | any 任一真 | 无 if 恒真。字段与事件不匹配的原子求值 False。
"""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass, field
from typing import Any

from mewcode.permission.rules import _glob_re


class CondError(ValueError):
    """条件表达式语法错误——加载期校验用。"""


_ATOM_RE = re.compile(r"^(!?)\s*([a-zA-Z_]+)(?::(path|re))?\((.*)\)\s*$")
_FIELDS = ("tool", "arg", "text")
_STYLES = ("fnmatch", "path", "re")


@dataclass(frozen=True)
class Atom:
    """单个条件原子：字段 + 匹配方式 + 反向标记 + 预编译模式。"""

    field: str                 # tool|arg|text
    style: str                 # fnmatch|path|re
    pattern: str
    negate: bool
    matcher: Any               # re.Pattern | None（fnmatch 不需要）

    def eval(self, payload: dict) -> bool:
        val = payload.get(self.field)
        ok = False
        if isinstance(val, str):
            if self.style == "re":
                ok = bool(self.matcher.search(val))
            elif self.style == "path":
                ok = bool(self.matcher.match(val.replace("\\", "/")))
            else:
                ok = fnmatch.fnmatchcase(val, self.pattern)
        return (not ok) if self.negate else ok


def compile_atom(raw: str) -> Atom:
    """`[!]field[:style](pattern)` → Atom；语法坏抛 CondError。"""
    m = _ATOM_RE.match(raw.strip())
    if not m:
        raise CondError(
            f"原子语法错误: {raw!r}（应为 field[:style](pattern)）"
        )
    neg, fld, style, pat = m.groups()
    fld = fld.strip().lower()
    if fld not in _FIELDS:
        raise CondError(f"未知条件字段: {fld}（支持 {', '.join(_FIELDS)}）")
    style = style or "fnmatch"
    pat = pat.strip()
    if not pat:
        raise CondError(f"模式为空: {raw!r}")
    matcher = None
    if style == "re":
        try:
            matcher = re.compile(pat)
        except re.error as e:
            raise CondError(f"正则不可编译 {pat!r}: {e}") from e
    elif style == "path":
        matcher = _glob_re(pat)
    return Atom(fld, style, pat, bool(neg), matcher)


@dataclass(frozen=True)
class Cond:
    """编译后的条件：mode + 原子列表；atoms 空 = 恒真。"""

    atoms: tuple[Atom, ...] = field(default_factory=tuple)
    mode: str = "all"          # all|any

    def eval(self, payload: dict) -> bool:
        if not self.atoms:
            return True
        vals = (a.eval(payload) for a in self.atoms)
        return all(vals) if self.mode == "all" else any(vals)


_ALWAYS = Cond()


def compile_if(if_dict: Any) -> Cond:
    """`if:` 段 → Cond；缺省恒真，all/any 互斥校验。"""
    if if_dict is None:
        return _ALWAYS
    if not isinstance(if_dict, dict):
        raise CondError("if 应为映射（all 或 any）")
    has_all, has_any = "all" in if_dict, "any" in if_dict
    if has_all and has_any:
        raise CondError("all 与 any 不能混用")
    if not has_all and not has_any:
        raise CondError("if 需要 all 或 any 键")
    mode = "all" if has_all else "any"
    items = if_dict[mode]
    if not isinstance(items, list):
        raise CondError(f"{mode} 应为原子列表")
    return Cond(tuple(compile_atom(str(s)) for s in items), mode)
