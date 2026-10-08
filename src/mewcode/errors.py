"""统一异常体系。"""


class MewCodeError(Exception):
    """MewCode 所有自定义异常的基类。"""


class ConfigError(MewCodeError):
    """配置文件缺失或非法，启动即失败。"""


class ProviderError(MewCodeError):
    """API 请求、网络或响应解析失败。"""
