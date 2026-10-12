"""Hook 规则模型：三要素 dataclass + 三层 YAML 加载 + 集中校验 + 分层热更缓存。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from mewcode.errors import MewCodeError
from mewcode.hooks.cond import Cond, CondError, compile_if

EVENTS = (
    "session_start", "session_end",
    "user_message", "assistant_message",
    "round_start",
    "tool_pre", "tool_post",
)
ACTION_TYPES = ("command", "prompt", "http", "agent")
# 各动作必填字段
_REQUIRED = {"command": "run", "http": "url", "prompt": "text", "agent": "prompt"}


class HookLoadError(MewCodeError):
    """单条 hook 条目校验失败——跳过不阻断其余。"""


@dataclass(frozen=True)
class Action:
    """动作：类型固定，字段按需填，{{x}} 占位由事件 payload 渲染。"""

    type: str                  # command|prompt|http|agent
    run: str = ""              # command：shell 命令模板
    url: str = ""              # http
    method: str = "POST"       # http
    body: str = ""             # http 请求体模板
    text: str = ""             # prompt 注入文本模板
    prompt: str = ""           # agent 占位
    timeout: float = 10.0      # command/http
    async_: bool = False       # 后台异步（tool_pre 禁配）
    once: bool = False         # 会话内只触发一次
    deny: str = ""             # tool_pre 拦截原因模板


@dataclass(frozen=True)
class Hook:
    """一条规则：event + 编译后条件 + 动作；source 定位告警。"""

    event: str
    cond: Cond
    action: Action
    source: str = ""           # "path:行号"


# 分层"上次成功版"缓存：文件改坏时回退，防闪断
_LAST_GOOD: dict[Path, list[Hook]] = {}


def _parse_hook(item: Any, loc: str) -> Hook:
    if not isinstance(item, dict):
        raise HookLoadError("条目应为映射")
    event = item.get("event")
    if event not in EVENTS:
        raise HookLoadError(
            f"event 非法: {event!r}（支持 {', '.join(EVENTS)}）"
        )
    adict = item.get("action")
    if not isinstance(adict, dict):
        raise HookLoadError("action 缺失或不是映射")
    atype = adict.get("type")
    if atype not in ACTION_TYPES:
        raise HookLoadError(
            f"action.type 非法: {atype!r}（支持 {', '.join(ACTION_TYPES)}）"
        )
    req = _REQUIRED[atype]
    if not adict.get(req):
        raise HookLoadError(f"{atype} 动作缺必填字段 {req}")
    try:
        cond = compile_if(item.get("if"))
    except CondError as e:
        raise HookLoadError(f"if 条件: {e}") from e
    if adict.get("async") and event == "tool_pre":
        raise HookLoadError("tool_pre 事件不允许 async（拦截必须同步）")
    action = Action(
        type=atype,
        run=str(adict.get("run") or ""),
        url=str(adict.get("url") or ""),
        method=str(adict.get("method") or "POST"),
        body=str(adict.get("body") or ""),
        text=str(adict.get("text") or ""),
        prompt=str(adict.get("prompt") or ""),
        timeout=float(adict.get("timeout") or 10.0),
        async_=bool(adict.get("async")),
        once=bool(adict.get("once")),
        deny=str(adict.get("deny") or ""),
    )
    return Hook(event=event, cond=cond, action=action, source=loc)


def load_files(paths: list[Path]) -> tuple[list[Hook], list[str]]:
    """三层合并加载：返回 (全部有效规则, warnings)。

    整文件解析失败 → 回退该文件的上次成功版（无则空）+ warning；
    单条校验失败 → 跳过 + warning，不影响同文件其余条目。
    """
    rules: list[Hook] = []
    warnings: list[str] = []
    for path in paths:
        if not path.exists():
            _LAST_GOOD.pop(path, None)
            continue
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (yaml.YAMLError, OSError) as e:
            warnings.append(f"{path}: 解析失败，沿用上次版本（{e}）")
            rules.extend(_LAST_GOOD.get(path, []))
            continue
        items = (data or {}).get("hooks")
        if items is None:
            _LAST_GOOD[path] = []
            continue
        if not isinstance(items, list):
            warnings.append(f"{path}: hooks 应为列表，沿用上次版本")
            rules.extend(_LAST_GOOD.get(path, []))
            continue
        hooks = []
        for i, item in enumerate(items):
            try:
                hooks.append(_parse_hook(item, f"{path}:{i + 1}"))
            except HookLoadError as e:
                warnings.append(f"{path}:{i + 1}: {e}")
        _LAST_GOOD[path] = hooks
        rules.extend(hooks)
    return rules, warnings
