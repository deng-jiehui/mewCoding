"""危险命令黑名单：正则硬拦，无配置入口，任何模式都不能放开。

清单覆盖 POSIX 与 Windows 双平台；匹配前对命令 strip + 忽略大小写。
"""

from __future__ import annotations

import re

# (正则, 人话原因)
_RAW: list[tuple[str, str]] = [
    # POSIX 递归删除：目标为根/家目录/通配，且位于命令尾部
    (
        r"\brm\b[^|;&]*?-\w*[rf]\w*[^|;&]*\s(/\*?|~/?|\*|\$HOME/?)\s*$",
        "递归删除根目录或家目录",
    ),
    # Windows 系统盘根目录删除
    (r"\b(rd|rmdir|del|erase)\b[^|;&]*\s[a-zA-Z]:\\\*?\s*$", "删除盘符根目录"),
    (
        r"\bRemove-Item\b[^|;&]*-[a-zA-Z]*[rRfF][a-zA-Z]*[^|;&]*[a-zA-Z]:\\",
        "递归删除盘符目录",
    ),
    # 磁盘/分区操作
    (r"\bmkfs[\w.]*\b", "格式化文件系统"),
    (r"\bdd\b[^|;&]*of=/dev/", "dd 直写块设备"),
    (r"\bformat\s+[a-zA-Z]:", "格式化磁盘"),
    (r"\bdiskpart\b", "diskpart 磁盘分区工具"),
    (r">\s*/dev/sd[a-z]", "重定向写块设备"),
    # 关机重启
    (r"\b(shutdown|reboot|poweroff|halt|init\s+[06])\b", "关机或重启系统"),
    # 远程脚本管道执行（curl|wget 输出直接喂 shell）
    (r"\b(curl|wget)\b[^|]*\|\s*(sudo\s+)?(ba|z|fi)?sh\b", "远程脚本管道执行"),
    # 递归滥权根路径
    (r"\bchmod\b[^|;&]*-R[^|;&]*\b777\b[^|;&]*\s/\s*$", "递归 chmod 777 根路径"),
    (r"\bchown\b[^|;&]*-R[^|;&]*\s/\s*$", "递归 chown 根路径"),
    # fork 炸弹 :(){ :|:& };:
    (r":\s*\(\s*\)\s*\{\s*:\s*\|\s*:\s*&\s*\}", "fork 炸弹"),
]

DANGEROUS_PATTERNS: list[tuple[re.Pattern, str]] = [
    (re.compile(p, re.IGNORECASE), reason) for p, reason in _RAW
]


def check_command(command: str) -> str | None:
    """命中黑名单返回原因串；安全返回 None。"""
    cmd = command.strip()
    for pattern, reason in DANGEROUS_PATTERNS:
        if pattern.search(cmd):
            return reason
    return None
