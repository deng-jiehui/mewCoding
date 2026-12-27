"""按服务器地址和模型名称保守识别支持短输出选项的本机后端。"""

import re
from urllib.parse import urlsplit


def local_direct_retry(base_url: str, model: str) -> bool:
    """只自动选择本机 Qwen3 系列，其他兼容服务由部署者显式指定。"""
    return urlsplit(base_url).hostname in {"127.0.0.1", "::1", "localhost"} and bool(
        re.search(r"(?:^|[/:\s])qwen3(?:[.\-_:]|$)", model, re.IGNORECASE)
    )
