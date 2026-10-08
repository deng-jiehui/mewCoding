"""protocol → Provider 实例。新增后端在此注册一行。"""

from __future__ import annotations

from mewcode.config import Config
from mewcode.errors import ConfigError
from mewcode.providers.anthropic import AnthropicProvider
from mewcode.providers.base import Provider
from mewcode.providers.openai import OpenAIProvider

_PROVIDERS: dict[str, type[Provider]] = {
    "anthropic": AnthropicProvider,
    "openai": OpenAIProvider,
}


def create_provider(config: Config) -> Provider:
    """按 config.protocol 实例化对应 Provider。"""
    try:
        cls = _PROVIDERS[config.protocol]
    except KeyError:
        raise ConfigError(f"未知 protocol: {config.protocol!r}") from None
    return cls(config)
