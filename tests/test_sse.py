"""SSE 解析器单测。"""

import httpx

from mewcode.providers.sse import ServerSentEvent, iter_sse


def make_response(body: bytes) -> httpx.Response:
    return httpx.Response(200, content=body)


async def collect(body: bytes) -> list[ServerSentEvent]:
    return [e async for e in iter_sse(make_response(body))]


async def test_single_event():
    evts = await collect(b"data: hello\n\n")
    assert evts == [ServerSentEvent(event="message", data="hello")]


async def test_named_event_and_multiline_data():
    evts = await collect(b"event: delta\ndata: l1\ndata: l2\n\n")
    assert evts == [ServerSentEvent(event="delta", data="l1\nl2")]


async def test_comment_and_crlf_and_eof_flush():
    # 注释行忽略、CRLF 兼容、流尾无空行也要 flush
    evts = await collect(b": ping\r\ndata: a\r\n\r\ndata: b")
    assert [e.data for e in evts] == ["a", "b"]


async def test_event_without_data_not_yielded():
    evts = await collect(b"event: ping\n\ndata: x\n\n")
    assert evts == [ServerSentEvent(event="message", data="x")]


async def test_data_no_space_after_colon():
    evts = await collect(b"data:x\n\n")
    assert evts[0].data == "x"
