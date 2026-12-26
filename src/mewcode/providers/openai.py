"""OpenAI Chat Completions 后端：POST {base_url}/chat/completions，SSE 流式。

base_url 按 OpenAI 生态惯例含 /v1，如 https://api.openai.com/v1。
兼容推理模型的 delta.reasoning_content → ThinkingDelta。
"""

from __future__ import annotations

import json
from typing import AsyncIterator

import httpx

from mewcode.config import Config
from mewcode.errors import ProviderError
from mewcode.providers.base import (
    Done,
    Message,
    Provider,
    ReminderBlock,
    StreamEvent,
    SystemBlock,
    TextBlock,
    TextDelta,
    ThinkingDelta,
    ToolCallDone,
    ToolResultBlock,
    ToolSpec,
    TRUNCATED_STOP_REASONS,
    ToolUseBlock,
    normalize_system,
    reminder_text,
)
from mewcode.providers.sse import iter_sse


def _serialize(m: Message) -> list[dict]:
    """内部 Message → OpenAI 消息列表（一条内部消息可展开成多条）。"""
    if isinstance(m.content, str):
        return [{"role": m.role, "content": m.content}]
    texts: list[str] = []
    uses: list[ToolUseBlock] = []
    results: list[ToolResultBlock] = []
    for b in m.content:
        if isinstance(b, TextBlock):
            texts.append(b.text)
        elif isinstance(b, ToolUseBlock):
            uses.append(b)
        elif isinstance(b, ToolResultBlock):
            results.append(b)
        elif isinstance(b, ReminderBlock):
            texts.append(reminder_text(b.text))

    out: list[dict] = []
    if uses:
        # OpenAI 的 tool_calls 挂在 assistant 消息上
        out.append(
            {
                "role": "assistant",
                "content": "".join(texts) or None,
                "tool_calls": [
                    {
                        "id": u.id,
                        "type": "function",
                        "function": {
                            "name": u.name,
                            "arguments": json.dumps(u.input, ensure_ascii=False),
                        },
                    }
                    for u in uses
                ],
            }
        )
    # 一个批次的所有工具结果必须紧跟调用，不能被偏好、计划或复核提示隔开。
    for r in results:
        out.append({"role": "tool", "tool_call_id": r.tool_use_id, "content": r.content})
    if texts and not uses:
        out.append({"role": m.role, "content": "".join(texts)})
    return out


def _normalize_usage(u: dict | None) -> dict | None:
    """openai usage → 统一键：保留原生键，补 canonical 别名。"""
    if not u:
        return u
    out = dict(u)
    if "prompt_tokens" in u:
        out["input_tokens"] = u["prompt_tokens"]
    if "completion_tokens" in u:
        out["output_tokens"] = u["completion_tokens"]
    cached = (u.get("prompt_tokens_details") or {}).get("cached_tokens")
    if cached is not None:
        out["cache_read_input_tokens"] = cached
    return out


class OpenAIProvider(Provider):
    def __init__(
        self, config: Config, client: httpx.AsyncClient | None = None
    ) -> None:
        self._cfg = config
        self._client = client or httpx.AsyncClient(timeout=config.request_timeout)

    def _payload(
        self,
        messages: list[Message],
        system: "str | list[SystemBlock] | None",
        tools: list[ToolSpec] | None,
    ) -> dict:
        sys_blocks = normalize_system(system)
        # openai 无 cache_control 概念：全部拍平为单条 system 消息（前缀稳定利于自动缓存）
        sys_text = "\n\n".join(b.text for b in sys_blocks)
        msgs = [{"role": "system", "content": sys_text}] if sys_text else []
        for m in messages:
            msgs.extend(_serialize(m))
        body: dict = {
            "model": self._cfg.model,
            "messages": msgs,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.parameters,
                    },
                }
                for t in tools
            ]
        return body

    async def stream(
        self,
        messages: list[Message],
        *,
        system: "str | list[SystemBlock] | None" = None,
        tools: list[ToolSpec] | None = None,
    ) -> AsyncIterator[StreamEvent]:
        cfg = self._cfg
        headers = {"Authorization": f"Bearer {cfg.api_key}"}
        url = f"{cfg.base_url}/chat/completions"
        try:
            async with self._client.stream(
                "POST", url, headers=headers, json=self._payload(messages, system, tools)
            ) as resp:
                if resp.status_code != 200:
                    snippet = (await resp.aread())[:300].decode(errors="replace")
                    raise ProviderError(f"HTTP {resp.status_code}: {snippet}")

                stop_reason: str | None = None
                usage: dict | None = None
                pending: dict[int, dict] = {}  # tool_calls index → 进行中的调用
                flushed = False

                def flush_pending() -> list[ToolCallDone]:
                    nonlocal flushed
                    if flushed:
                        return []
                    flushed = True
                    if stop_reason in TRUNCATED_STOP_REASONS:
                        return []
                    out = []
                    for slot in pending.values():
                        try:
                            args = json.loads(slot["buf"] or "{}")
                        except json.JSONDecodeError as e:
                            raise ProviderError(
                                f"工具 {slot['name']} 参数 JSON 解析失败: {e}"
                            ) from e
                        out.append(ToolCallDone(slot["id"], slot["name"], args))
                    return out

                async for evt in iter_sse(resp):
                    if evt.data == "[DONE]":
                        for e_ in flush_pending():
                            yield e_
                        yield Done(stop_reason, _normalize_usage(usage))
                        return
                    try:
                        data = json.loads(evt.data)
                    except json.JSONDecodeError as e:
                        raise ProviderError(f"SSE data JSON 解析失败: {e}") from e
                    if "error" in data:
                        raise ProviderError(f"API error: {str(data['error'])[:300]}")
                    if data.get("usage"):
                        usage = data["usage"]
                    for choice in data.get("choices", []):
                        delta = choice.get("delta") or {}
                        for tc in delta.get("tool_calls") or []:
                            slot = pending.setdefault(
                                tc.get("index", 0), {"id": "", "name": "", "buf": ""}
                            )
                            if tc.get("id"):
                                slot["id"] = tc["id"]
                            fn = tc.get("function") or {}
                            if fn.get("name"):
                                slot["name"] += fn["name"]
                            slot["buf"] += fn.get("arguments") or ""
                        if rc := delta.get("reasoning_content"):
                            yield ThinkingDelta(rc)
                        if c := delta.get("content"):
                            yield TextDelta(c)
                        if choice.get("finish_reason"):
                            stop_reason = choice["finish_reason"]
                            for e_ in flush_pending():
                                yield e_
                    # 流尾兜底：没收到 finish_reason 也 flush
                for e_ in flush_pending():
                    yield e_
        except httpx.HTTPError as e:
            raise ProviderError(f"网络错误: {e}") from e
