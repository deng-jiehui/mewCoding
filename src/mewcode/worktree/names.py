"""worktree 目录名校验 + flatSlug 扁平化。

输入允许 `/` 做语义嵌套（team/alice），但落盘与分支名统一 `/`→`+`：
Git 分支的 `/` 是命名空间分隔符，`worktree-team/alice` 与 `worktree-team`
会撞 directory/file 冲突。校验防的是 LLM 输入触发的路径遍历。
"""

from __future__ import annotations

import re

_NAME_RE = re.compile(r"^[A-Za-z0-9][\w./-]{0,63}$")
# 子 Agent 自动隔离目录名（sweep 只认这个前缀，不碰用户手动建的）
AGENT_PREFIX = "agent-a"


def validate_name(name: str) -> tuple[str | None, str]:
    """校验用户输入名。返回 (flat_slug|None, 错误信息)。"""
    name = (name or "").strip()
    if not name:
        return None, "名称不能为空"
    if not _NAME_RE.match(name):
        return None, (
            f"名称非法: {name!r}（允许字母/数字/_/-/.//，"
            "须以字母数字开头，≤64 字符）"
        )
    if "//" in name or name.endswith("/"):
        return None, f"名称非法: {name!r}（不允许空路径段）"
    for seg in name.split("/"):
        if seg in (".", ".."):
            return None, f"名称非法: {name!r}（不允许 . / .. 段）"
    return name.replace("/", "+"), ""


def agent_name(rand_hex: str) -> str:
    """子 Agent 临时 worktree 名：agent-a<7hex>。"""
    return f"{AGENT_PREFIX}{rand_hex[:7].lower()}"
