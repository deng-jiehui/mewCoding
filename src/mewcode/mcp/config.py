"""MCP server 配置：用户级 + 项目级两层 merge，${VAR} 容忍展开。"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import yaml

_ENV_RE = re.compile(r"\$\{(\w+)\}")


@dataclass(frozen=True)
class ServerConfig:
    name: str
    type: Literal["stdio", "http"]
    command: str | None = None
    args: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    url: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    timeout: float = 60.0
    read_only_tools: tuple[str, ...] = ()


def _expand(value: str, where: str, warnings: list[str]) -> str:
    """${VAR} 展开；变量缺失 → warning + 空串（不把字面量当凭证发出去）。"""

    def repl(m: re.Match) -> str:
        name = m.group(1)
        if name not in os.environ:
            warnings.append(f"{where}: 环境变量 {name} 未定义，展开为空串")
            return ""
        return os.environ[name]

    return _ENV_RE.sub(repl, value)


def _expand_map(raw, where, warnings) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        warnings.append(f"{where}: 应为 map，跳过")
        return {}
    return {
        str(k): _expand(str(v), f"{where}.{k}", warnings)
        for k, v in raw.items()
    }


def _parse_server(name: str, raw, warnings: list[str]) -> ServerConfig | None:
    where = f"mcp_servers.{name}"
    if not isinstance(raw, dict):
        warnings.append(f"{where}: 条目应为 map，跳过")
        return None
    stype = raw.get("type")
    command, url = raw.get("command"), raw.get("url")
    if stype is None:
        stype = "stdio" if command else "http" if url else None
        if stype is None:
            warnings.append(f"{where}: 缺 command 或 url，跳过")
            return None
    if stype not in ("stdio", "http"):
        warnings.append(f"{where}: type 非法 {stype!r}，跳过")
        return None
    if stype == "stdio" and not command:
        warnings.append(f"{where}: stdio 缺 command，跳过")
        return None
    if stype == "http" and not url:
        warnings.append(f"{where}: http 缺 url，跳过")
        return None
    args = raw.get("args") or []
    if not isinstance(args, list):
        warnings.append(f"{where}: args 应为列表，跳过")
        return None
    read_only = raw.get("read_only_tools") or []
    if not isinstance(read_only, list) or any(not isinstance(tool, str) for tool in read_only):
        warnings.append(f"{where}: read_only_tools 应为工具名称列表")
        read_only = []
    return ServerConfig(
        name=name,
        type=stype,
        command=str(command) if command else None,
        args=tuple(str(a) for a in args),
        env=_expand_map(raw.get("env"), f"{where}.env", warnings),
        url=str(url) if url else None,
        headers=_expand_map(raw.get("headers"), f"{where}.headers", warnings),
        timeout=float(raw.get("timeout") or 60.0),
        read_only_tools=tuple(read_only),
    )


def _read_servers(path: Path | None, warnings: list[str]) -> dict:
    """读单个配置文件的 mcp_servers map；坏文件/缺 key 视为空。"""
    if path is None or not path.is_file():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (yaml.YAMLError, OSError) as e:
        warnings.append(f"{path}: 读取失败 {e}，忽略该层")
        return {}
    servers = (data or {}).get("mcp_servers")
    if servers is None:
        return {}
    if not isinstance(servers, dict):
        warnings.append(f"{path}: mcp_servers 应为 map，忽略该层")
        return {}
    return servers


def load_mcp_servers(
    project: Path | None, user: Path | None
) -> tuple[dict[str, ServerConfig], list[str]]:
    """两层合并：用户级为底，项目级同名覆盖。返回 (servers, warnings)。"""
    warnings: list[str] = []
    merged: dict = {}
    merged.update(_read_servers(user, warnings))      # 用户级先铺底
    merged.update(_read_servers(project, warnings))   # 项目级覆盖
    servers: dict[str, ServerConfig] = {}
    for name, raw in merged.items():
        cfg = _parse_server(str(name), raw, warnings)
        if cfg is not None:
            servers[cfg.name] = cfg
    return servers, warnings
