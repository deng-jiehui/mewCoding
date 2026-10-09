"""环境信息块：每轮重新生成，动态内容不走缓存。"""

from __future__ import annotations

import platform
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from mewcode.config import Config


def build_env_block(cwd: Path, config: "Config") -> str:
    return (
        "# 环境\n"
        f"工作目录: {cwd}\n"
        f"平台: {platform.system()} {platform.release()} ({platform.machine()})\n"
        f"Python: {platform.python_version()}\n"
        f"日期: {date.today().isoformat()}\n"
        f"后端: {config.protocol} · {config.model}"
    )
