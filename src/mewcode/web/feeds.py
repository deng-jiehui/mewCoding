"""按请求取回管理员指定的 RSS 2.0，查询只在本进程匹配，不跟随文章链接。"""

from __future__ import annotations

import re
from urllib.parse import urlsplit
from xml.parsers import expat

import httpx

from .passages import clean, terms
from .reader import _Text, validate_pages
from .sources import _AGENT, Batch, Hit, InvalidResponse
from .topics import subject_words

_MAX_BYTES = 1_048_576
_TYPES = {"application/rss+xml", "application/xml", "text/xml"}
_FIELDS = {"title", "link", "description", "pubDate"}
_CONTEXT = re.compile(
    r"\b(?:past|today|latest|recent|last|days?|weeks?|month|year|news|search|find|headlines?|updates?)\b"
    r"|最新|近期|最近|近一周|今日|今天|(?:过去|過去)[一七0-9]+[天周週]|新聞|新闻|查找|查询|搜索|有哪些|请问|請問",
    re.IGNORECASE,
)


def _parse(data: bytes) -> list[dict[str, str]]:
    """只保留直接子字段。禁用文档类型、实体和外部引用，限制体积、嵌套与条数。"""
    path = []
    items = []
    row = {}
    found = False
    nodes = 0

    def reject(*_):
        raise InvalidResponse()

    def start(tag, _attrs):
        nonlocal found, nodes
        nodes += 1
        if len(path) >= 32 or nodes > 12_000:
            reject()
        path.append(tag)
        if path == ["rss", "channel"]:
            found = True
        if len(path) == 4 and path[:3] == ["rss", "channel", "item"] and tag in _FIELDS:
            if tag in row:
                reject()
            row[tag] = []

    def body(text):
        if len(path) == 4 and path[-1] in row:
            row[path[-1]].append(text)

    def end(_tag):
        if path == ["rss", "channel", "item"]:
            if len(items) < 150 and _FIELDS <= row.keys():
                items.append(
                    {name: "".join(text).strip() for name, text in row.items()}
                )
            row.clear()
        path.pop()

    parser = expat.ParserCreate("UTF-8")
    parser.StartDoctypeDeclHandler = reject
    parser.EntityDeclHandler = reject
    parser.ExternalEntityRefHandler = reject
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = body
    try:
        parser.Parse(data, True)
    except (expat.ExpatError, LookupError) as exc:
        raise InvalidResponse() from exc
    if not found:
        reject()
    return items


def _summary(text: str) -> str:
    parser = _Text()
    try:
        parser.feed(text[:8192])
        parser.close()
    except (AssertionError, ValueError):
        return ""
    return clean(" ".join(parser.body), 750)


def _keywords(text: str) -> set[str]:
    return subject_words(_CONTEXT.sub(" ", text).strip())


class Feeds:
    def __init__(self, urls: tuple[str, ...], *, transport=None):
        if len(urls) > 4:
            raise ValueError("至多配置四个新闻订阅源")
        self.urls = {f"rss{i}": url for i, url in enumerate(validate_pages(urls), 1)}
        self.transport = transport

    def names(self, domains: list[str]) -> list[str]:
        return [
            name
            for name, url in self.urls.items()
            if not domains
            or any(
                urlsplit(url).netloc == d or urlsplit(url).netloc.endswith("." + d)
                for d in domains
            )
        ]

    async def fetch(self, name: str, queries: list[str]) -> Batch:
        url = self.urls[name]
        # 独立客户端，不携带模型、搜索服务和用户的认证信息，不向站点发送问题。
        async with (
            httpx.AsyncClient(
                transport=self.transport,
                timeout=10,
                trust_env=False,
                follow_redirects=False,
            ) as client,
            client.stream(
                "GET",
                url,
                headers={"User-Agent": _AGENT, "Accept-Encoding": "identity"},
            ) as response,
        ):
            response.raise_for_status()
            if (
                response.status_code != 200
                or response.headers.get("Content-Type", "")
                .split(";", 1)[0]
                .strip()
                .lower()
                not in _TYPES
                or response.headers.get("Content-Encoding", "identity").lower()
                != "identity"
            ):
                raise InvalidResponse()
            data = bytearray()
            async for part in response.aiter_bytes():
                if len(data) + len(part) > _MAX_BYTES:
                    raise InvalidResponse()
                data.extend(part)
        host = urlsplit(url).netloc
        hits = []
        needed = [_keywords(q) for q in queries]
        for row in _parse(bytes(data)):
            link = row["link"]
            if not link.startswith(f"https://{host}/") or len(link) > 2048:
                continue
            title = clean(row["title"], 150)
            text = _summary(row["description"])
            if not title or not text or text == title:
                continue
            words = terms(f"{title} {text}")
            # 多词主题至少匹配两个词，同时覆盖一半主题。只计正文或标题中的词。
            matched = tuple(
                i
                for i, target in enumerate(needed)
                if target
                and len(target & words)
                >= max(min(2, len(target)), (len(target) + 1) // 2)
            )
            if matched:
                hits.append(Hit(link, title, text, row["pubDate"], topics=matched))
        return Batch(hits)
