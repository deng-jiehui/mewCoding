"""已命中页面的受限补读。所有目标均为测试域名，不访问真实网络。"""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
import pytest

from mewcode.web.api import Settings, create_app

PAGE = "https://docs.example.org/lang/introduction.html"
SECOND = "https://science.example.org/data/"
TOKEN = "x" * 40


def settings(database="sqlite://", **options):
    return Settings(
        database_url=database,
        credentials=[{"token": TOKEN, "tenant": "team", "user": "person"}],
        searxng="https://search.example.org",
        **options,
    )


def hit(url=PAGE, snippet="Arcturus document summary"):
    return {
        "title": "Arcturus document",
        "url": url,
        "content": snippet,
    }


def page():
    return httpx.Response(
        200,
        headers={"Content-Type": "text/html; charset=UTF-8"},
        text=(
            "<header>navigation</header>"
            "<main><h1>Arcturus</h1><div hidden>wrong1</div>"
            "<style>.wrong2{}</style><script>wrong3</script>"
            "<nav>wrong4</nav><aside>wrong5</aside>"
            "<p aria-hidden='true'>wrong6</p><p>Arcturus document</p>"
            + "<p>auxiliary text</p>"
            * 450
            + "<p>Arcturus takes <b>28 days</b> to rotate.</p></main>"
            "<footer>wrong7</footer>"
        ),
    )


def robots(body="User-agent: *\nAllow: /"):
    return httpx.Response(200, text=body, headers={"Set-Cookie": "do=notforward"})


async def query(pages, handler, *, hits=None, **options):
    seen = []

    def route(req):
        if req.url.host == "search.example.org":
            return httpx.Response(
                200,
                json={"results": [hit()] if hits is None else hits},
                headers={"Set-Cookie": "session=private; Domain=example.org"},
            )
        assert req.method == "GET"
        assert not ({"authorization", "cookie", "referer"} & req.headers.keys())
        assert "Arcturus" not in str(req.url)
        assert req.headers["accept-encoding"] == "identity"
        seen.append(str(req.url))
        return handler(req)

    kwargs = {} if pages is None else {"reader_pages": pages}
    with TemporaryDirectory() as directory:
        database = "sqlite:///" + str(Path(directory) / "web.db")
        app = create_app(
            settings(database, **kwargs), transport=httpx.MockTransport(route)
        )
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://localhost"
            ) as c,
        ):
            res = await c.post(
                "/v1/search",
                headers={"Authorization": "Bearer " + TOKEN},
                json={"queries": ["Arcturus rotate"], "depth": "deep", **options},
            )
            assert res.status_code == 200
            return seen, res.json()


@pytest.mark.parametrize(
    "bad",
    [
        "http://docs.example.org/",
        "https://example.org:443/a",
        "https://example.org/doc?q=keyword",
        "https://example.org/doc#part",
        "https://example.org./doc",
        "https://user@example.org/",
        "https://*.example.org/",
        "https://127.0.0.1/public",
        "https://localhost/",
        "https://team.internal/api",
        "https://site.example.org/../admin",
        "https://site.example.org//docs",
        "https://site.example.org/%2e%2e/private",
        "https://site.example.org/docs\\target",
        "https://例子.中国/文档",
    ],
)
def test_reader_only_accepts_complete_static_https_pages(bad):
    with pytest.raises(ValueError):
        settings(reader_pages=[bad])


def test_reader_env(monkeypatch):
    token = [{"token": TOKEN, "tenant": "demo", "user": "tester"}]
    monkeypatch.setenv("MEW_WEB_CREDENTIALS", json.dumps(token))
    monkeypatch.setenv("MEW_WEB_READER_PAGES", PAGE + ", " + SECOND)
    assert Settings.from_env().reader_pages == (PAGE, SECOND)


async def test_read_exact_page_after_rank_without_search_terms_or_session():
    seen, report = await query(
        [PAGE, SECOND],
        lambda req: robots() if req.url.path == "/robots.txt" else page(),
        hits=[hit(), hit(SECOND)],
        limit=1,
    )
    assert seen == ["https://docs.example.org/robots.txt", PAGE]
    assert report["calls"] == 3
    assert report["reads"] == [{"id": "S1", "calls": 2, "status": "passage"}]
    assert len(report["attempts"]) == 1
    row = report["sources"][0]
    assert row["kind"] == "passage" and row["url"] == PAGE
    assert "28 days" in row["excerpt"]
    assert not any(word in row["excerpt"] for word in ("wrong", "navigation"))
    assert row["engines"] == ["searxng"] and len(row["excerpt"]) <= 1600


@pytest.mark.parametrize(
    "pages,options,item",
    [
        (None, {}, hit()),
        ([PAGE], {"depth": "snippets"}, hit()),
        ([PAGE], {}, hit(PAGE + "/unlisted")),
        ([PAGE], {}, hit("https://sub.docs.example.org/lang/introduction.html")),
        ([PAGE], {}, hit("https://docs.example.org/")),
        ([PAGE], {}, hit(PAGE + "?next=a")),
        ([PAGE], {}, hit(PAGE, "")),
        ([PAGE], {}, hit(SECOND)),
    ],
)
async def test_no_opt_in_or_no_exact_selected_evidence_never_opens_site(
    pages, options, item
):
    seen, report = await query(pages, lambda _: pytest.fail(), hits=[item], **options)
    assert not seen and report["calls"] == 1 and not report["reads"]


@pytest.mark.parametrize(
    "answer",
    [
        lambda: robots("User-agent: *\nDisallow: /lang/"),
        lambda: robots("User-agent: MewCodeReader\nDisallow: /"),
        lambda: robots("User-agent: *\nDisallow: /*.html$"),
        lambda: robots("User-agent: *\nCrawl-delay: 30"),
        lambda: robots("User-agent: *\nRequest-rate: 1/5"),
        lambda: httpx.Response(200, html="<html>blocked</html>"),
        lambda: httpx.Response(200, text="<html>unavailable</html>"),
        lambda: httpx.Response(200, text="service error"),
        lambda: httpx.Response(200, text="a" * 530_000),
        lambda: httpx.Response(302, headers={"Location": SECOND}),
        lambda: httpx.Response(429),
        lambda: httpx.Response(503),
        lambda: httpx.Response(401),
    ],
)
async def test_denied_or_uncertain_robots_never_fetch_page(answer):
    seen, report = await query([PAGE], lambda _: answer())
    assert seen == ["https://docs.example.org/robots.txt"]
    assert report["sources"][0]["kind"] == "snippet"
    assert report["calls"] == 2 and report["reads"][0]["calls"] == 1
    assert report["reads"][0]["status"] in {"blocked", "error"}


@pytest.mark.parametrize(
    "answer",
    [
        lambda: httpx.Response(302, headers={"Location": SECOND}),
        lambda: httpx.Response(403),
        lambda: httpx.Response(
            200, content=b"x", headers={"Content-Type": "image/png"}
        ),
        lambda: httpx.Response(200, html="x" * 2_100_000),
        lambda: httpx.Response(200, html="<p>Unrelated article</p>"),
        lambda: httpx.Response(200, html="<script>Arcturus rotates</script>"),
        lambda: httpx.Response(200, html="<p>Access denied</p>"),
        lambda: httpx.Response(200, html="<main aria-hidden='true'>Arcturus</main>"),
        lambda: httpx.Response(200, html="<main>Arcturus</main>"),
    ],
)
async def test_failed_or_unrelated_page_does_not_replace_snippet(answer):
    def route(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return answer()

    seen, report = await query([PAGE], route)
    assert seen == ["https://docs.example.org/robots.txt", PAGE]
    assert report["sources"][0]["kind"] == "snippet"
    assert report["calls"] == 3 and report["reads"][0]["calls"] == 2
    assert report["reads"][0]["status"] in {"skipped", "error"}


async def test_preserve_explicit_facts_and_budget():
    from mewcode.web.reader import Reader
    from mewcode.web.research import Query, Research
    from mewcode.web.sources import Sources

    pages = (PAGE, SECOND, "https://example.net/c.html", "https://example.org/d")
    seen = []

    def route(req):
        seen.append(str(req.url))
        if req.url.host == "search.example.org":
            return httpx.Response(
                200,
                json={"results": [hit(url, "Arcturus orbit radius") for url in pages]},
            )
        if req.url.path == "/robots.txt":
            return robots()
        return page()

    transport = httpx.MockTransport(route)
    async with httpx.AsyncClient(transport=transport) as c:
        research = Research(
            Sources(c, searxng="https://search.example.org"),
            reader=Reader(pages, transport=transport),
        )
        request = Query(queries=["Arcturus orbit radius"], depth="deep")
        for budget, expected in [(2, 1), (3, 3), (4, 3), (9, 5)]:
            seen.clear()
            report = await research.search(request, budget=budget)
            assert expected == report.calls == len(seen)
            assert all(s.kind == "snippet" for s in report.sources)
            assert all(rd.status == "skipped" for rd in report.reads)
