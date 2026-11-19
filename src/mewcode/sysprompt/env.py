"""执行环境基础信息：不推断项目运行环境，动态内容不走缓存。"""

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
        f"日期: {date.today().isoformat()}\n"
        f"后端: {config.protocol} · {config.model}\n"
        "项目解释器、依赖和测试命令以项目配置及实际执行结果为准。"
    )
