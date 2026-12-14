"""系统提示拼装：固定模块（缓存）→ env 块 → 可选模块插槽。"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Iterable

from mewcode.providers.base import SystemBlock
from mewcode.sysprompt.env import build_env_block
from mewcode.sysprompt.modules import FIXED_MODULES, PromptModule

if TYPE_CHECKING:
    from mewcode.config import Config


def build_system(
    config: "Config",
    *,
    extra_modules: Iterable[PromptModule] = (),
    env: str | None = None,
    identity: str | None = None,
) -> list[SystemBlock]:
    """拼系统提示块列表。

    顺序：七个固定模块（cache=True）→ env 块（cache=False）→
    可选模块（自定义指令 / 未来的 Skill / 记忆，cache=False）。
    env 可注入固定文本便于测试。
    """
    blocks = [
        SystemBlock(identity if identity is not None and module.key == "identity" else module.text, cache=True)
        for module in FIXED_MODULES
    ]
    blocks.append(
        SystemBlock(env if env is not None else build_env_block(Path.cwd(), config))
    )
    if config.system_prompt:
        blocks.append(SystemBlock(f"# 自定义指令\n{config.system_prompt}"))
    blocks.extend(SystemBlock(m.text, cache=m.cache) for m in extra_modules)
    return blocks
