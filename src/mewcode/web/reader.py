"""只在深度搜索已选中运维登记的页面时补读，绝不跟随搜索结果里的任意链接。"""

from __future__ import annotations

import asyncio
import re
from html.parser import HTMLParser
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from .passages import clean, retain_hit, select_passage, terms
from .research import PageRead, Report, domain

_BOT = "MewCodeReader"
_PATH = re.compile(r"/(?:[a-zA-Z0-9_-][a-zA-Z0-9._~-]*(?:/|$))*")
_SKIP = frozenset(
    [
        "head",
        "script",
        "style",
        "svg",
        "noscript",
        "iframe",
        "nav",
        "aside",
        "footer",
        "template",
        "form",
        "canvas",
    ]
)
_VOID = frozenset(
    [
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    ]
)


def validate_pages(pages: tuple[str, ...]) -> tuple[str, ...]:
    for page in pages:
        parts = urlsplit(page)
        if (
            len(page) > 1024
            or not _PATH.fullmatch(parts.path)
            or page != f"https://{domain(parts.netloc)}{parts.path}"
        ):
            raise ValueError("补读清单只接受公开、完整且无参数的 HTTPS 静态页面")
    return tuple(dict.fromkeys(pages))


class _Text(HTMLParser):
    """只收集静态文本，优先正文区域。不会执行脚本或加载其他资源。"""

    def __init__(self):
        super().__init__()
        self.stack = []
        self.hidden = 0
        self.main = 0
        self.body = []
        self.focus = []

    def handle_starttag(self, tag, attrs):
        if tag in _VOID:
            return
        values = dict(attrs)
        hidden = (
            tag in _SKIP or "hidden" in values or values.get("aria-hidden") == "true"
        )
        main = tag in {"article", "main"} or values.get("role") == "main"
        if len(self.stack) >= 256:
            raise ValueError("页面嵌套过深")
        self.stack.append((tag, hidden, main))
        self.hidden += hidden
        self.main += main

    def handle_endtag(self, tag):
        if tag in _VOID:
            return
        # 不完整标签只可能让提取范围缩小，不能靠错误的闭合标签取消隐藏。
        if self.stack and self.stack[-1][0] == tag:
            _, hidden, main = self.stack.pop()
            self.hidden -= hidden
            self.main -= main

    def handle_data(self, data):
        if not self.hidden and data.strip():
            self.body.append(data)
            if self.main:
                self.focus.append(data)


def _select(html: str, questions: list[str], snippet: str) -> str:
    parser = _Text()
    try:
        parser.feed(html)
        parser.close()
    except AssertionError as error:
        raise ValueError("页面包含无效标记") from error
    body = " ".join(" ".join(parser.focus or parser.body).split())
    keywords = terms(" ".join(questions))
    excerpt = clean(select_passage(body, "", keywords), 1600)
    if (
        len(excerpt) < 40
        or not terms(excerpt) & keywords
        or retain_hit(snippet, excerpt, keywords)
    ):
        return ""
    return excerpt


def _permitted(text: str, page: str) -> bool:
    # 在不同 Python 版本之间，无法可靠识别的通配规则按保守策略处理。
    lines = text.splitlines()
    for line in lines:
        field, separator, rule = line.split("#", 1)[0].partition(":")
        rule = rule.strip()
        if field.strip() and not separator:
            return False
        if (
            field.strip().lower() == "disallow"
            and ("*" in rule or "$" in rule)
            and "?" not in rule
            and urlsplit(page).path.startswith(rule.split("*", 1)[0].rstrip("$"))
        ):
            return False
    policy = RobotFileParser()
    policy.parse(lines)
    return (
        policy.can_fetch(_BOT, page)
        and not policy.crawl_delay(_BOT)
        and not policy.request_rate(_BOT)
    )


async def _download(client, url, *, robots=False):
    client.cookies.clear()
    async with client.stream("GET", url) as response:
        if robots and response.status_code in (404, 410):
            return ""
        expected = "text/plain" if robots else "text/html"
        media = response.headers.get("Content-Type", "").split(";", 1)[0].strip()
        if (
            response.status_code != 200
            or media.lower() != expected
            or response.headers.get("Content-Encoding", "identity").lower()
            != "identity"
        ):
            raise ValueError("只接受未压缩的文本")
        limit = 512 * 1024 if robots else 2_000_000
        data = bytearray()
        async for chunk in response.aiter_bytes():
            if len(data) + len(chunk) > limit:
                raise ValueError("响应过大")
            data.extend(chunk)
        return data.decode("utf-8-sig")


class Reader:
    def __init__(self, pages: tuple[str, ...], *, transport=None):
        self.pages = {page: page for page in validate_pages(pages)}
        self.transport = transport

    async def upgrade(
        self, report: Report, *, budget: int, room: int, timeout: float
    ) -> None:
        seen = set()
        for source in report.sources:
            if report.calls + 2 > budget or len(seen) == 2:
                break
            # 从服务端清单取完整地址。搜索命中只能选择已有项，不能提供请求参数。
            page = self.pages.get(source.url)
            if not page or source.host in seen or source.kind != "snippet":
                continue
            seen.add(source.host)
            receipt = PageRead(id=source.id, calls=1, status="error")
            report.reads.append(receipt)
            report.calls += 1
            try:
                async with (
                    asyncio.timeout(min(timeout, 6)),
                    httpx.AsyncClient(
                        transport=self.transport,
                        follow_redirects=False,
                        trust_env=False,
                        headers={
                            "User-Agent": _BOT + "/1.0",
                            "Accept-Encoding": "identity",
                        },
                    ) as client,
                ):
                    host = urlsplit(page).netloc
                    policy = await _download(
                        client, f"https://{host}/robots.txt", robots=True
                    )
                    if not _permitted(policy, page):
                        receipt.status = "blocked"
                        continue
                    receipt.calls += 1
                    report.calls += 1
                    body = await _download(client, page)
                questions = [report.queries[i - 1] for i in source.matched]
                excerpt = await asyncio.to_thread(
                    _select, body, questions, source.excerpt
                )
            except (TimeoutError, httpx.HTTPError, ValueError):
                continue
            receipt.status = "skipped"
            if excerpt:
                updated = source.model_copy(
                    update={"excerpt": excerpt, "kind": "passage"}
                )
                size = len(updated.model_dump_json().encode()) - len(
                    source.model_dump_json().encode()
                )
                if size <= room:
                    source.kind, source.excerpt = "passage", excerpt
                    receipt.status = "passage"
                    room -= size
