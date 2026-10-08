"""SSE（Server-Sent Events）行解析：httpx 响应 → 事件流。

规范要点：空行 dispatch 一个事件；':' 开头为注释行；
'field: value'（冒号后最多一个前导空格）；多条 data: 用 \\n 连接。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import AsyncIterator

import httpx


@dataclass(frozen=True)
class ServerSentEvent:
    event: str  # event: 字段值，缺省 "message"
    data: str  # 多行 data: 以 \n 连接


async def iter_sse(response: httpx.Response) -> AsyncIterator[ServerSentEvent]:
    """逐行解析 response 的 SSE 字节流。

    无 data 的空事件不产出；流尾无空行时 flush 残余 buffer。
    """
    event = "message"
    data_lines: list[str] = []
    async for raw in response.aiter_lines():
        line = raw.rstrip("\r")  # 兼容 CRLF
        if line == "":
            if data_lines:
                yield ServerSentEvent(event=event, data="\n".join(data_lines))
            event, data_lines = "message", []
            continue
        if line.startswith(":"):
            continue
        field, sep, value = line.partition(":")
        if sep and value.startswith(" "):
            value = value[1:]
        if field == "data":
            data_lines.append(value)
        elif field == "event":
            event = value
        # id/retry 等字段忽略
    if data_lines:
        yield ServerSentEvent(event=event, data="\n".join(data_lines))
