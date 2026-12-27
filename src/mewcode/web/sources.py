"""检索适配器。请求只发给运维配置的服务，绝不抓取模型或搜索结果给出的地址。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from urllib.parse import quote

import httpx

from .tables import select_rows

if TYPE_CHECKING:
    from .feeds import Feeds
    from .research import Query

_AGENT = "MewCode-Search/0.1 (https://github.com/deng-jiehui/mewCoding)"
_PERIOD = {"day": "pd", "week": "pw", "month": "pm", "year": "py"}


class InvalidResponse(ValueError):
    """上游响应格式不合法或超过大小限制。"""


async def read_json(http: httpx.AsyncClient, method: str, url: str, **kwargs) -> dict:
    async with http.stream(method, url, follow_redirects=False, **kwargs) as response:
        response.raise_for_status()
        return await read_object(response)


async def read_object(response: httpx.Response) -> dict:
    body = bytearray()
    async for chunk in response.aiter_bytes():
        if len(body) + len(chunk) > 2_000_000:
            raise InvalidResponse()
        body.extend(chunk)
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        raise InvalidResponse() from None
    if not isinstance(payload, dict):
        raise InvalidResponse()
    return payload


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


@dataclass(frozen=True)
class Hit:
    url: str
    title: str
    excerpt: str
    published: str = ""
    alias: str = ""
    topics: tuple[int, ...] = ()


@dataclass(frozen=True)
class Batch:
    hits: list[Hit]
    unavailable: int = 0


@dataclass(frozen=True)
class Sources:
    http: httpx.AsyncClient
    tavily: str = field(default="", repr=False)
    brave: str = field(default="", repr=False)
    searxng: str = ""
    deepseek: str = field(default="", repr=False)
    public: bool = False
    feeds: Feeds | None = field(default=None, repr=False)

    async def extract(self, urls: list[str], query: str) -> dict[str, str]:
        """只向原检索服务请求已召回页面的相关段落，不跟随返回的新链接。"""
        payload = await read_json(
            self.http,
            "POST",
            "https://api.tavily.com/extract",
            headers={"Authorization": f"Bearer {self.tavily}", "User-Agent": _AGENT},
            json={
                "urls": urls,
                "query": query,
                "chunks_per_source": 2,
                "extract_depth": "advanced",
                "format": "text",
            },
        )
        results = payload.get("results")
        if not isinstance(results, list):
            raise InvalidResponse()
        return {
            item["url"]: _text(item.get("raw_content"))
            for item in results
            if isinstance(item, dict) and item.get("url") in urls
        }

    async def chinese_title(self, name: str) -> Batch:
        """只接受同站主命名空间的完整标题。简繁体或别名需能从原查询逐项追溯。"""
        if not self.public or not re.fullmatch(
            r"[\u4e00-\u9fff][\u4e00-\u9fff0-9·]{1,31}", name
        ):
            return Batch([])
        data = await read_json(
            self.http,
            "GET",
            "https://zh.wikipedia.org/w/api.php",
            params={
                "action": "query",
                "format": "json",
                "formatversion": 2,
                "titles": name,
                "prop": "extracts",
                "redirects": 1,
                "converttitles": 1,
                "explaintext": 1,
                "exintro": 1,
                "exlimit": 1,
                "exchars": 720,
            },
            headers={"User-Agent": _AGENT},
        )
        query = data.get("query")
        if not isinstance(query, dict):
            raise InvalidResponse()
        title = name
        for key in ("normalized", "converted", "redirects"):
            items = query.get(key, [])
            if not isinstance(items, list) or len(items) > 1:
                raise InvalidResponse()
            for item in items:
                if (
                    not isinstance(item, dict)
                    or item.get("from") != title
                    or "tofragment" in item
                ):
                    return Batch([])
                title = _text(item.get("to"))
                if not re.fullmatch(r"[\w ·（）()'-]{1,120}", title):
                    return Batch([])
        pages = query.get("pages")
        if (
            not isinstance(pages, list)
            or len(pages) != 1
            or not isinstance(pages[0], dict)
        ):
            return Batch([])
        page = pages[0]
        intro = _text(page.get("extract"))
        if (
            page.get("ns") != 0
            or page.get("title") != title
            or "missing" in page
            or not intro
        ):
            return Batch([])
        key = quote(title.replace(" ", "_"), safe="()_")
        url = "https://zh.wikipedia.org/wiki/" + key
        return Batch([Hit(url, title, intro, alias=name if name != title else "")])

    async def introductions(self, host: str, titles: dict[str, str]) -> dict[str, str]:
        """只查固定百科 API 的纯文本导语，逐项核对原始标题。"""
        return await self._wiki(host, titles, intro=True)

    async def article(self, host: str, title: str, url: str) -> dict[str, str]:
        """正文一次只取一个词条，地址固定，不跟随候选页面中的链接。"""
        return await self._wiki(host, {title: url}, intro=False)

    async def _wiki(self, host, titles, *, intro):
        if (
            host not in {"zh.wikipedia.org", "en.wikipedia.org"}
            or not titles
            or len(titles) > (3 if intro else 1)
            or any(not t.strip() or "|" in t for t in titles)
        ):
            return {}
        params = {
            "action": "query",
            "prop": "extracts",
            "titles": "|".join(titles),
            "explaintext": 1,
            "exlimit": 3 if intro else 1,
            "formatversion": 2,
            "format": "json",
        }
        if intro:
            params.update(exintro=1, exchars=1400)
        payload = await read_json(
            self.http,
            "GET",
            f"https://{host}/w/api.php",
            params=params,
            headers={"User-Agent": _AGENT},
        )
        query = payload.get("query")
        pages = query.get("pages") if isinstance(query, dict) else None
        if not isinstance(pages, list):
            raise InvalidResponse()
        return {
            titles[title]: _text(page.get("extract"))
            for page in pages
            if isinstance(page, dict) and (title := _text(page.get("title"))) in titles
        }

    async def table(
        self, host: str, title: str, url: str, field: set[str]
    ) -> dict[str, str]:
        if (
            host not in {"en.wikipedia.org", "zh.wikipedia.org"}
            or not title.strip()
            or any(c in title for c in ":|")
        ):
            return {}
        payload = await read_json(
            self.http,
            "GET",
            f"https://{host}/w/api.php",
            params={
                "action": "parse",
                "format": "json",
                "formatversion": 2,
                "page": title,
                "prop": "text",
                "disableeditsection": 1,
                "disablelimitreport": 1,
            },
            headers={"User-Agent": _AGENT},
        )
        page = payload.get("parse")
        if not isinstance(page, dict) or page.get("title") != title:
            return {}
        row = select_rows(_text(page.get("text")), field)
        return {url: row} if row else {}

    def names(self, query: Query) -> list[str]:
        names = [
            n for n in ("tavily", "brave", "searxng", "deepseek") if getattr(self, n)
        ]
        if self.feeds and query.topic == "news":
            names.extend(self.feeds.names(query.domains))
        if self.public and query.topic != "news":
            allowed = set(query.domains)
            if not allowed or allowed & {
                "wikipedia.org",
                "en.wikipedia.org",
                "zh.wikipedia.org",
            }:
                names.append("wikipedia")
            if "github.com" in allowed or (
                not allowed
                and (
                    query.topic == "code"
                    or any(
                        re.search(r"github|开源|代码库|repository", q, re.IGNORECASE)
                        for q in query.queries
                    )
                )
            ):
                names.append("github")
        return names

    async def fetch(self, name: str, text: str, query: Query) -> Batch:
        if self.feeds and name in self.feeds.urls:
            return await self.feeds.fetch(name, query.queries)
        limit = min(10, query.limit + 3)
        headers = {"User-Agent": _AGENT, "Accept": "application/json"}
        if name == "brave":
            headers["X-Subscription-Token"] = self.brave
            params = {"q": text, "count": limit, "extra_snippets": "true"}
            if query.freshness:
                params["freshness"] = _PERIOD[query.freshness]
            data = await read_json(
                self.http,
                "GET",
                "https://api.search.brave.com/res/v1/news/search"
                if query.topic == "news"
                else "https://api.search.brave.com/res/v1/web/search",
                params=params,
                headers=headers,
            )
            web = data if query.topic == "news" else data.get("web")
            items = web.get("results") if isinstance(web, dict) else None
        elif name == "tavily":
            headers["Authorization"] = f"Bearer {self.tavily}"
            body = {
                "query": text,
                "search_depth": "advanced",
                "max_results": limit,
                "chunks_per_source": 3,
                "include_answer": False,
                "topic": "news" if query.topic == "news" else "general",
            }
            if query.freshness:
                body["time_range"] = query.freshness
            if query.domains:
                body["include_domains"] = query.domains
            data = await read_json(
                self.http,
                "POST",
                "https://api.tavily.com/search",
                json=body,
                headers=headers,
            )
            items = data.get("results")
        elif name == "deepseek":
            headers["Authorization"] = f"Bearer {self.deepseek}"
            data = await read_json(
                self.http,
                "POST",
                "https://api.deepseek.com/v1/tools/search",
                json={"query": text[:128], "count": limit, "need_content": False},
                headers=headers,
            )
            items = data.get("results")
        elif name == "searxng":
            params = {"q": text, "format": "json"}
            if query.topic == "news":
                params["categories"] = "news"
            if query.freshness:
                params["time_range"] = query.freshness
            data = await read_json(
                self.http,
                "GET",
                self.searxng.rstrip("/") + "/search",
                params=params,
                headers=headers,
            )
            items = data.get("results")
        elif name == "wikipedia":
            lang = "zh" if re.search(r"[\u4e00-\u9fff]", text) else "en"
            if query.domains and "wikipedia.org" not in query.domains:
                # 仅能切换到已支持且在允许范围内的语言，不接收任意上游地址。
                if f"{lang}.wikipedia.org" not in query.domains:
                    lang = "zh" if lang == "en" else "en"
                if f"{lang}.wikipedia.org" not in query.domains:
                    return Batch([])
            wiki = f"https://{lang}.wikipedia.org"
            data = await read_json(
                self.http,
                "GET",
                wiki + "/w/rest.php/v1/search/page",
                params={"q": text, "limit": limit},
                headers=headers,
            )
            items = data.get("pages")
        elif name == "github":
            params = {"q": text, "per_page": limit}
            data = await read_json(
                self.http,
                "GET",
                "https://api.github.com/search/repositories",
                params=params,
                headers=headers,
            )
            items = data.get("items")
        else:
            raise ValueError("未知检索服务")
        if not isinstance(items, list):
            raise InvalidResponse()
        # 自建聚合源可能在结果可用时报告部分故障。仅返回数量，屏蔽内部诊断。
        failures = data.get("unresponsive_engines") if name == "searxng" else None
        unavailable = len(failures) if isinstance(failures, list) else 0
        if name == "searxng":
            # 同一页可能含几十个结果，应先按域名与相关性过滤，再应用用户的条数限制。
            limit = 30
        hits = []
        for item in items[:limit]:
            if not isinstance(item, dict):
                continue
            if name == "wikipedia":
                key = _text(item.get("key"))
                if key:
                    hits.append(
                        Hit(
                            wiki + "/wiki/" + quote(key, safe="()_"),
                            _text(item.get("title")),
                            _text(item.get("excerpt"))
                            or _text(item.get("description")),
                        )
                    )
                continue
            if name == "github":
                description = _text(item.get("description"))
                if language := _text(item.get("language")):
                    description = f"仓库主要语言 {language}。{description}"
                hits.append(
                    Hit(
                        _text(item.get("html_url")),
                        _text(item.get("full_name")),
                        description,
                        _text(item.get("created_at")),
                    )
                )
                continue
            excerpt = next(
                (
                    _text(item.get(k))
                    for k in ("content", "description", "summary", "snippet")
                    if _text(item.get(k))
                ),
                "",
            )
            snippets = item.get("extra_snippets")
            if isinstance(snippets, list):
                excerpt += " " + " ".join(_text(s) for s in snippets[:4])
            published = next(
                (
                    _text(item.get(k))
                    for k in ("published_date", "publishedDate", "page_age", "date")
                    if _text(item.get(k))
                ),
                "",
            )
            hits.append(
                Hit(
                    _text(item.get("url")), _text(item.get("title")), excerpt, published
                )
            )
        return Batch(hits, unavailable)
