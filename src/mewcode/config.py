"""YAML 配置加载：查找、解析、校验。"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field

from mewcode.errors import ConfigError

# 配置搜索顺序：--config 指定 > ./mewcode.yaml > ~/.mewcode/config.yaml
_LOCAL_NAME = "mewcode.yaml"
_HOME_PATH = Path.home() / ".mewcode" / "config.yaml"

_ENV_RE = re.compile(r"\$\{(\w+)\}")
_PROTOCOLS = ("anthropic", "openai")
_REQUIRED = ("protocol", "model", "base_url", "api_key")
_WEB_SEARCH_KEY_ENV = {"deepseek": "DEEPSEEK_API_KEY", "tavily": "TAVILY_API_KEY"}


@dataclass(frozen=True)
class WebSearchConfig:
    provider: Literal["deepseek", "tavily", "mewcode"]
    api_key: str = field(repr=False)
    base_url: str = field(default="", repr=False)


class CollaborationConfig(BaseModel):
    """单轮自动协同预算，显式后台任务仍由原管理器管理。"""

    model_config = ConfigDict(extra="forbid", frozen=True)
    mode: Literal["auto", "lead", "off"] = "auto"
    workers: int = Field(default=3, ge=2, le=4)
    max_rounds: int = Field(default=4, ge=1, le=8)
    timeout_seconds: float = Field(default=60, ge=0.1, le=300)
    review: bool = True
    repair_once: bool = True
    local_action_choice: bool = True


@dataclass
class Config:
    protocol: Literal["anthropic", "openai"]
    model: str
    base_url: str
    api_key: str
    thinking_budget: int = 0
    max_tokens: int = 8192
    system_prompt: str | None = None
    request_timeout: float = 120.0
    max_iterations: int = 30  # Agent Loop 单轮任务最大迭代数
    cache_prompt: bool = True  # anthropic 打 cache_control 断点；调试用
    permission_mode: str = "default"  # strict | default | permissive
    context_window: int = 200_000  # 模型上下文窗口（压缩触发基准）
    memory_enabled: bool = True    # 自动笔记 + 指令文件 + 记忆索引注入
    session_persist: bool = True   # 会话 JSONL 存档与 /resume
    # SubAgent（Phase 12）
    enable_subagent_background: bool = True   # false → fork/后台调用报错
    model_tiers: dict = field(default_factory=dict)  # haiku/sonnet/opus → 模型名
    # Worktree（Phase 13）：worktrees: {link_dirs: [...], max_age_hours: 24}
    worktrees: dict = field(default_factory=dict)
    web_search: WebSearchConfig | None = None
    verification_commands: tuple[str, ...] = ()
    adaptive_learning: bool = True
    collaboration: CollaborationConfig = field(default_factory=CollaborationConfig)


def find_config_path(cli_path: str | None) -> Path:
    """返回第一个存在的配置文件路径，都找不到则抛 ConfigError。"""
    candidates = ([Path(cli_path)] if cli_path else []) + [
        Path.cwd() / _LOCAL_NAME,
        _HOME_PATH,
    ]
    for p in candidates:
        if p.is_file():
            return p
    where = str(candidates[0]) if cli_path else f"./{_LOCAL_NAME} 或 {_HOME_PATH}"
    raise ConfigError(f"找不到配置文件：{where}")


def _opt_int(raw: dict, key: str, default: int) -> int:
    """可选整数字段：缺省用 default；显式给了就按值（含 0，交给业务校验）。"""
    v = raw.get(key)
    return default if v is None else int(v)


def _opt_bool(raw: dict, key: str, default: bool) -> bool:
    """可选布尔字段：缺省用 default。"""
    v = raw.get(key)
    return default if v is None else bool(v)


def _expand_env(value: str) -> str:
    """展开 ${ENV_VAR} 引用；变量未定义时抛 ConfigError。"""

    def repl(m: re.Match) -> str:
        name = m.group(1)
        if name not in os.environ:
            raise ConfigError(f"环境变量 {name} 未定义（配置中的 ${{{name}}} 无法展开）")
        return os.environ[name]

    return _ENV_RE.sub(repl, value)


def _online_search(raw: dict) -> WebSearchConfig:
    # 项目内的 YAML 只能选择接入方式，不能决定访问令牌会发送到哪个主机。
    if set(raw) != {"provider"}:
        raise ConfigError("mewcode 联网搜索只接受 provider，地址和令牌请用环境变量")
    base = os.environ.get("MEW_WEB_BASE_URL", "").rstrip("/")
    token = os.environ.get("MEW_WEB_USER_TOKEN", "")
    try:
        target = urlsplit(base)
        local = target.scheme == "http" and target.hostname in {"localhost", "127.0.0.1", "::1"}
        valid = (
            target.hostname
            and (target.scheme == "https" or local)
            and target.port != 0
            and target.username is None
            and not re.search(r"[\s\\?#\x00-\x1f\x7f]", base)
        )
    except ValueError:
        valid = False
    if not valid:
        raise ConfigError("MEW_WEB_BASE_URL 需设为可信 HTTPS 服务或本机 HTTP 根地址")
    # 静态令牌和外部身份平台的访问令牌由服务端分别校验。
    if not (
        32 <= len(token) <= 8192
        and token.isascii() and token.isprintable()
        and " " not in token
    ):
        raise ConfigError("请通过 MEW_WEB_USER_TOKEN 配置有效的用户访问令牌")
    return WebSearchConfig("mewcode", token, base)


def _parse_web_search(raw: object) -> WebSearchConfig | None:
    if raw is None or raw is False:
        return None
    if not isinstance(raw, dict):
        raise ConfigError("web_search 必须是 YAML 映射或 false")

    provider = raw.get("provider", "deepseek")
    if provider == "mewcode":
        return _online_search(raw)
    if provider not in ("deepseek", "tavily"):
        raise ConfigError("web_search.provider 可选 deepseek、tavily 或 mewcode")
    env_name = _WEB_SEARCH_KEY_ENV[provider]
    key = raw.get("api_key", "${" + env_name + "}")
    if not isinstance(key, str):
        raise ConfigError("web_search.api_key 必须是字符串")
    key = _expand_env(key).strip()
    if not key or not key.isascii() or not key.isprintable():
        raise ConfigError("web_search.api_key 必须是非空的可打印 ASCII 字符串")
    return WebSearchConfig(provider, key)


def _collaboration(raw: object) -> CollaborationConfig:
    # YAML 1.1 会把未加引号的 off 解成 False。
    if raw is False:
        return CollaborationConfig(mode="off")
    if isinstance(raw, dict) and raw.get("mode") is False:
        raw = {**raw, "mode": "off"}
    return CollaborationConfig.model_validate(raw)


def _verification_commands(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or any(
        not isinstance(command, str) or not command.strip() for command in value
    ):
        raise ConfigError("verification_commands 必须是非空命令字符串的列表")
    return tuple(command.strip() for command in value)


def load_config(path: Path) -> Config:
    """读取并校验配置文件；任何不合法都抛 ConfigError。"""
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise ConfigError(f"YAML 解析失败 {path}: {e}") from e
    except OSError as e:
        raise ConfigError(f"无法读取配置文件 {path}: {e}") from e
    if not isinstance(raw, dict):
        raise ConfigError(f"配置文件 {path} 内容必须是 YAML 映射")
    return parse_config(raw)


def parse_config(raw: dict) -> Config:
    missing = [k for k in _REQUIRED if not raw.get(k)]
    if missing:
        raise ConfigError(f"配置缺少必填字段: {', '.join(missing)}")

    protocol = str(raw["protocol"])
    if protocol not in _PROTOCOLS:
        raise ConfigError(f"protocol 非法: {protocol!r}，可选值: {'/'.join(_PROTOCOLS)}")

    try:
        cfg = Config(
            protocol=protocol,  # type: ignore[arg-type]
            model=str(raw["model"]),
            base_url=str(raw["base_url"]).rstrip("/"),
            api_key=_expand_env(str(raw["api_key"])),
            thinking_budget=int(raw.get("thinking_budget") or 0),
            max_tokens=int(raw.get("max_tokens") or 8192),
            system_prompt=(
                str(raw["system_prompt"]) if raw.get("system_prompt") else None
            ),
            request_timeout=float(raw.get("request_timeout") or 120.0),
            max_iterations=_opt_int(raw, "max_iterations", 30),
            cache_prompt=_opt_bool(raw, "cache_prompt", True),
            permission_mode=str(raw.get("permission_mode") or "default"),
            context_window=_opt_int(raw, "context_window", 200_000),
            memory_enabled=_opt_bool(raw, "memory_enabled", True),
            session_persist=_opt_bool(raw, "session_persist", True),
            enable_subagent_background=_opt_bool(
                raw, "enable_subagent_background", True
            ),
            model_tiers={
                str(k): str(v)
                for k, v in (raw.get("model_tiers") or {}).items()
            },
            worktrees=raw.get("worktrees") or {},
            web_search=_parse_web_search(raw.get("web_search")),
            adaptive_learning=_opt_bool(raw, "adaptive_learning", True),
            collaboration=_collaboration(raw.get("collaboration", {})),
            verification_commands=_verification_commands(raw.get("verification_commands")),
        )
    except (TypeError, ValueError) as e:
        raise ConfigError(f"配置数值字段非法: {e}") from e

    if cfg.max_iterations <= 0:
        raise ConfigError("max_iterations 必须为正整数")
    if cfg.permission_mode not in ("strict", "default", "permissive"):
        raise ConfigError(
            f"permission_mode 非法: {cfg.permission_mode}"
            "（可选 strict | default | permissive）"
        )
    if cfg.thinking_budget < 0:
        raise ConfigError("thinking_budget 不能为负数")
    if cfg.context_window <= 0:
        raise ConfigError("context_window 必须为正整数")
    if cfg.thinking_budget and cfg.thinking_budget >= cfg.max_tokens:
        raise ConfigError(
            f"thinking_budget({cfg.thinking_budget}) 必须小于 max_tokens({cfg.max_tokens})"
        )
    return cfg
