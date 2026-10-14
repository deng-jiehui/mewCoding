"""SubAgent 角色定义：frontmatter 解析 + 四层扫描加载。

角色文件 = YAML frontmatter（camelCase 字段）+ Markdown 正文（系统提示）。
致命错误（缺 name/description/围栏坏）→ 文件跳过；
非致命（model/permissionMode 非法）→ warning + fallback 默认值，文件仍加载。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

# model 合法值：inherit | 档位别名 | 字面模型名（由 runner 经 config.model_tiers 解析）
MODEL_TIERS = ("haiku", "sonnet", "opus")
_MODEL_LIT_RE = re.compile(r"^[a-zA-Z0-9][\w.\-]{2,}$")
_PERM_MODES = ("strict", "default", "permissive", "dontask")
_ISOLATIONS = ("", "worktree")


@dataclass(frozen=True)
class AgentRole:
    """一个可调用的子 Agent 角色（frontmatter + 正文系统提示）。"""

    name: str              # 唯一名（小写）
    desc: str              # 一句话用途
    source: Path           # 源文件
    layer: str             # plugin|builtin|user|project
    mtime: float
    tools: tuple[str, ...] = ()        # 白名单；空 = 不收窄
    disallowed: tuple[str, ...] = ()   # 黑名单，从生效集剔除
    model: str = "inherit"             # inherit|haiku|sonnet|opus|<字面名>
    permission_mode: str = "default"   # strict|default|permissive（dontAsk 已映射）
    max_turns: int = 0                 # 0 = 继承 config.max_iterations
    system_prompt: str = ""            # systemPrompt 字段优先，否则正文
    isolation: str = ""                # "" | "worktree"（非法值 fallback ""）


def _split_frontmatter(text: str) -> tuple[dict, str]:
    """`---` 围栏拆分 (meta, body)；坏格式返回 ({}, "")。"""
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip() != "---":
        return {}, ""
    close = next(
        (i for i, ln in enumerate(lines[1:], 1) if ln.rstrip() == "---"),
        None,
    )
    if close is None:
        return {}, ""
    try:
        meta = yaml.safe_load("".join(lines[1:close]))
    except yaml.YAMLError:
        return {}, ""
    if not isinstance(meta, dict):
        return {}, ""
    return meta, "".join(lines[close + 1:])


def parse_role(path: Path, layer: str) -> tuple[AgentRole | None, list[str]]:
    """解析单个角色文件。返回 (role|None, warnings)。

    None = 致命错误跳过；warnings 含非致命 fallback 说明。
    """
    warns: list[str] = []
    try:
        meta, body = _split_frontmatter(path.read_text(encoding="utf-8"))
    except OSError as e:
        return None, [f"agent[{layer}] {path}: 读取失败 {e}"]
    if not meta:
        return None, [f"agent[{layer}] {path}: frontmatter 缺失或非法"]

    name = str(meta.get("name") or "").strip().lower()
    desc = str(meta.get("description") or "").strip()
    if not name:
        return None, [f"agent[{layer}] {path}: 缺少必填字段 name"]
    if not desc:
        return None, [f"agent[{layer}] {path}: 缺少必填字段 description"]

    # model：inherit | 档位别名 | 字面名；其余 → warning + inherit
    raw_model = str(meta.get("model") or "inherit").strip()
    if raw_model in ("inherit", *MODEL_TIERS) or _MODEL_LIT_RE.match(raw_model):
        model = raw_model
    else:
        warns.append(
            f"agent[{layer}] {path}: model 非法 {raw_model!r}，fallback inherit"
        )
        model = "inherit"

    # permissionMode：dontAsk → permissive（声明层别名）；非法 → warning + default
    raw_mode = str(meta.get("permissionMode") or "default").strip().lower()
    if raw_mode == "dontask":
        mode = "permissive"
    elif raw_mode in _PERM_MODES:
        mode = raw_mode
    else:
        warns.append(
            f"agent[{layer}] {path}: permissionMode 非法"
            f" {meta.get('permissionMode')!r}，fallback default"
        )
        mode = "default"

    try:
        max_turns = int(meta.get("maxTurns") or 0)
    except (TypeError, ValueError):
        warns.append(f"agent[{layer}] {path}: maxTurns 非法，fallback 0")
        max_turns = 0

    raw_iso = str(meta.get("isolation") or "").strip().lower()
    if raw_iso in _ISOLATIONS:
        isolation = raw_iso
    else:
        warns.append(
            f"agent[{layer}] {path}: isolation 非法 {raw_iso!r}，fallback 无隔离"
        )
        isolation = ""

    return AgentRole(
        name=name, desc=desc, source=path, layer=layer,
        mtime=path.stat().st_mtime,
        tools=tuple(str(t) for t in (meta.get("tools") or [])),
        disallowed=tuple(str(t) for t in (meta.get("disallowedTools") or [])),
        model=model, permission_mode=mode, max_turns=max_turns,
        system_prompt=str(meta.get("systemPrompt") or "").strip() or body.strip(),
        isolation=isolation,
    ), warns


def scan(
    roots: list[tuple[str, Path]],
) -> tuple[dict[str, AgentRole], list[str]]:
    """roots 按优先级从高到低传；同名高层先占坑。

    返回 (index, warnings)：致命错误文件跳过，其余照常加载。
    """
    index: dict[str, AgentRole] = {}
    warnings: list[str] = []
    for layer, root in roots:
        if not root.is_dir():
            continue
        for md in sorted(root.glob("*.md")):
            role, warns = parse_role(md, layer)
            warnings.extend(warns)
            if role is None:
                continue
            if role.name not in index:
                index[role.name] = role  # 高层先占，低层同名被覆盖
    return index, warnings
