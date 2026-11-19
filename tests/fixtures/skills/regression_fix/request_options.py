"""开发样例：旧 timeout 别名遗漏，供临时副本中的修复重放使用。"""


def build_request(**options):
    """返回请求选项；未知参数和新旧参数冲突应抛出 TypeError。"""
    request_timeout = options.pop("request_timeout", 30)
    if options:
        raise TypeError("不支持的参数: " + ", ".join(sorted(options)))
    return {"request_timeout": request_timeout}
