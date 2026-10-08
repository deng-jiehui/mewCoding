"""全局文案：默认系统提示词与启动横幅。"""

from rich.align import Align
from rich.console import Console
from rich.panel import Panel
from rich.text import Text

from mewcode import __version__

# 默认系统提示词；config.system_prompt 未配置时作为兜底
SYSTEM_PROMPT = (
    "You are MewCode, a command-line AI coding assistant. "
    "You answer concisely and accurately, prefer showing code over prose, "
    "and admit uncertainty instead of guessing."
)

# 启动横幅的猫（MewCode 的吉祥物）
CAT_BANNER = r""" /\_/\
( o.o )
 > ^ <"""


def render_banner(console: Console, *, protocol: str, model: str) -> None:
    """打印启动横幅：猫 + 版本与当前后端信息。"""
    body = Align.left(
        Text.assemble(
            (CAT_BANNER, "bold magenta"),
            "\n",
            ("MewCode ", "bold cyan"),
            (f"v{__version__}", "dim"),
            "\n",
            (f"{protocol} · {model}", "cyan"),
        )
    )
    console.print(Panel(body, border_style="magenta", padding=(0, 2)))
