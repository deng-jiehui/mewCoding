"""订阅内容来自实时请求，域名、证据、日期及调用预算仍受搜索接口约束。"""

from datetime import UTC, datetime

import httpx
import pytest

from mewcode.web.api import Settings, create_app
from mewcode.web.research import Query, Research
from mewcode.web.sources import Sources

from .test_reader import TOKEN

FEED = "https://docs.example.org/news/feed/"
OTHER = "https://notes.example.org/feed.xml"
DAY = datetime.now(UTC).strftime("%a, %d %b %Y %H:%M:%S +0000")


def item(title, path, text, stamp=DAY):
    return (
        f"<item><title>{title}</title><pubDate>{stamp}</pubDate>"
        f"<link>https://docs.example.org/{path}</link>"
        f"<description><![CDATA[{text}]]></description></item>"
    )


def rss(items):
    return f'<rss version="2.0"><channel>{items}</channel></rss>'


def reply(body):
    return httpx.Response(
        200, text=body, headers={"Content-Type": "application/rss+xml"}
    )


def cfg(database="sqlite://", **kwargs):
    return Settings(
        credentials=[{"token": TOKEN, "tenant": "team", "user": "person"}],
        database_url=database,
        **kwargs,
    )


async def test_live_feed_is_polled_once_for_all_subqueries_and_never_fetches_item_links(
    tmp_path,
):
    hits = []

    def handler(req):
        hits.append(str(req.url))
        assert req.method == "GET" and str(req.url) == FEED
        assert "Authorization" not in req.headers and "Cookie" not in req.headers
        assert not req.content and req.headers["Accept-Encoding"] == "identity"
        return reply(
            rss(
                item("Atlas", "one", "<b>Atlas probe</b> left. <script>hidden</script>")
                + item("海洋", "two", "海洋觀測站已建成。")
                + item("Other", "three", "New public data unrelated to the subject.")
                + item(
                    "Atlas probe",
                    "old",
                    "Atlas probe left",
                    "Tue, 02 Jan 2001 12:00:00 GMT",
                )
                + item("Atlas probe", "title", "")
                + item("Atlas probe", "trap", "Atlas probe data").replace(
                    "docs.example.org", "docs.example.org.outside.test"
                )
            )
        )

    app = create_app(
        cfg("sqlite:///" + str(tmp_path / "rss.db"), news_feeds=(FEED, FEED)),
        transport=httpx.MockTransport(handler),
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={"Authorization": "Bearer " + TOKEN},
        ) as client,
    ):
        caps = (await client.get("/v1/capabilities")).json()
        assert caps["sources"] == ["rss"] and FEED not in str(caps)
        payload = {
            "queries": ["Atlas probe", "海洋觀測站", "unrelated topic Mercury"],
            "topic": "news",
            "freshness": "week",
        }
        for _ in range(2):
            result = await client.post("/v1/search", json=payload)
            assert result.status_code == 200
            r = result.json()
            assert "hidden" not in str(r) and "<b>" not in str(r)
            assert r["calls"] == len(r["attempts"]) == 1
            assert r["uncovered"] == ["unrelated topic Mercury"]
            assert {s["url"].split("/")[-1]: s["matched"] for s in r["sources"]} == {
                "one": [1],
                "two": [2],
            }
            assert "订阅" in r["guidance"]
        assert hits == [FEED, FEED]
        await client.post("/v1/search", json={**payload, "topic": "general"})
        await client.post(
            "/v1/search", json={**payload, "domains": ["foreign.example.org"]}
        )
        assert hits == [FEED, FEED]


@pytest.mark.parametrize(
    "value",
    [
        "http://docs.example.org/feed",
        "https://127.0.0.1/feed",
        "https://docs.example.org/feed#fragment",
        "https://user@docs.example.org/feed",
        "https://docs.example.org/feed?api_key=x",
        "https://data.internal/rss",
    ],
)
def test_admin_feed_configuration_requires_fixed_public_https_endpoint(value):
    with pytest.raises(ValueError):
        cfg(news_feeds=(value,))


@pytest.mark.parametrize(
    "bad",
    [
        httpx.Response(302, headers={"Location": "https://example.org/outside"}),
        httpx.Response(200, text=rss(""), headers={"Content-Type": "text/html"}),
        httpx.Response(
            200,
            text=rss(""),
            headers={
                "Content-Type": "application/xml",
                "Content-Encoding": "identity, identity",
            },
        ),
        reply("<html>not a feed</html>"),
        reply("<rss><channel>"),
        reply('<!DOCTYPE rss [<!ENTITY fake "bad">]>' + rss("")),
        reply('<!DOCTYPE rss SYSTEM "file:///var/data">' + rss("")),
        reply(rss("<child>" * 45 + "nested" + "</child>" * 45)),
        reply(rss("X" * 1_050_000)),
    ],
)
async def test_malformed_streams_are_reported_as_unavailable_without_retry(bad):
    from mewcode.web.feeds import Feeds

    calls = []

    def handler(req):
        calls.append(str(req.url))
        return bad

    feeds = Feeds((FEED,), transport=httpx.MockTransport(handler))
    async with httpx.AsyncClient() as http:
        report = await Research(Sources(http, feeds=feeds)).search(
            Query(queries=["Atlas"], topic="news")
        )
    assert report.unavailable and not report.sources and calls == [FEED]
    assert FEED not in report.feedback() and "/var/" not in report.feedback()


async def test_feed_budget_and_dates_share_regular_limits():
    from mewcode.web.feeds import Feeds

    calls = []

    def serve(req):
        calls.append(str(req.url))
        if req.url.host == "index.test":
            return httpx.Response(200, json={"results": []})
        return reply(rss(item("Atlas", "one", "Atlas news here")))

    transport = httpx.MockTransport(serve)
    feeds = Feeds((FEED, OTHER), transport=transport)
    query = Query(queries=["Atlas", "Beta"], topic="news", depth="deep")
    async with httpx.AsyncClient(transport=transport) as http:
        web = Research(Sources(http, searxng="https://index.test", feeds=feeds))
        for budget in range(6):
            calls.clear()
            r = await web.search(query, budget=budget)
            assert r.calls == len(calls) == min(4, budget)
            if budget:
                assert calls[0].startswith("https://index.test/")
            assert calls.count(FEED) <= 1 and calls.count(OTHER) <= 1
    with pytest.raises(ValueError):
        Feeds(tuple(f"https://example.org/feed/{i}" for i in range(5)))


def test_configured_only_in_the_backend_and_empty_by_default(monkeypatch):
    import json
    from pathlib import Path

    import yaml

    monkeypatch.setenv(
        "MEW_WEB_CREDENTIALS",
        json.dumps([{"token": TOKEN, "tenant": "team", "user": "person"}]),
    )
    for variable in ("MEW_WEB_JWT", "MEW_WEB_MODEL_CONFIG", "MEW_WEB_NEWS_FEEDS"):
        monkeypatch.delenv(variable, raising=False)
    assert Settings.from_env().news_feeds == ()
    monkeypatch.setenv("MEW_WEB_NEWS_FEEDS", f" {FEED} , ,{OTHER}")
    assert Settings.from_env().news_feeds == (FEED, OTHER)
    compose = Path(__file__).parents[2] / "compose.web.yaml"
    deployment = yaml.safe_load(compose.read_text(encoding="utf-8"))
    assert "MEW_WEB_NEWS_FEEDS" in deployment["services"]["web"]["environment"]


async def test_only_feed_available_assistant_uses_live_result_and_honors_no_match():
    import json

    from mewcode.web.assistant import Assistant, Chat, Model
    from mewcode.web.feeds import Feeds

    from .test_assistant import reply

    payloads = []

    def handler(req):
        if req.url.host == "model.test":
            payloads.append(json.loads(req.content))
            return reply("Atlas probe launched [S1].")
        assert str(req.url) == FEED
        return reply_feed()

    def reply_feed():
        return httpx.Response(
            200,
            text=rss(item("Atlas probe", "latest", "Atlas probe launched.")),
            headers={"Content-Type": "application/xml"},
        )

    transport = httpx.MockTransport(handler)
    feeds = Feeds((FEED,), transport=transport)
    async with httpx.AsyncClient(transport=transport) as client:
        bot = Assistant(
            Model(client, "https://model.test/v1", "small", "", "", tool_calling=False),
            Research(Sources(client, feeds=feeds)),
        )
        yes = await bot.answer(Chat(message="Latest Atlas probe news"))
        assert yes.citations and yes.search_calls == 1 and yes.model_calls == 1
        assert "Atlas probe launched" in str(payloads[0]["messages"][-1])
        no = await bot.answer(Chat(message="Weekly glacier news"))
        assert not no.citations and no.search_status == "empty"
        assert no.search_calls == 1 and len(payloads) == 1
