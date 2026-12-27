"""新闻需要可核对的日期，百科背景不应填满新闻检索的证据窗口。"""

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from mewcode.web.questions import public_question
from mewcode.web.research import Query, Research
from mewcode.web.sources import Sources


def dated_page(relative_day, path="current"):
    stamp = datetime.now(UTC).date() + timedelta(days=relative_day)
    return {
        "url": f"https://press.example.org/{path}",
        "title": f"Robot Lab {path}",
        "content": "Robot Lab launches a new service.",
        "publishedDate": stamp.isoformat(),
    }


async def test_recent_news_is_not_filled_with_untimed_encyclopedia_hits():
    calls = []

    def handler(req):
        calls.append(req.url.host)
        return httpx.Response(200, json={"results": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        web = Research(Sources(client, public=True, searxng="https://index.test"))
        q = Query(queries=["Robot Lab"], freshness="week", topic="news", depth="deep")
        report = await web.search(q)
        assert calls == ["index.test"]
        assert report.uncovered == q.queries and not report.sources
        assert "日期" in report.guidance and "没有发生" in report.guidance
        unavailable = await Research(Sources(client, public=True)).search(q)
        assert not unavailable.attempts and not unavailable.sources
        assert any("新闻" in msg for msg in unavailable.warnings)


async def test_filter_invalid_out_of_range_and_future_metadata_before_dedup():
    requests = []
    items = [
        {**dated_page(0, "index"), "publishedDate": "unknown"},
        dated_page(-20),
        dated_page(3, "future"),
        dated_page(-2),
    ]

    def handler(req):
        requests.append(req.url.params)
        return httpx.Response(200, json={"results": items})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        r = await Research(Sources(client, searxng="https://index.test")).search(
            Query(queries=["Robot Lab"], freshness="week", topic="news")
        )
    assert len(requests) == r.calls == 1
    assert requests[0]["categories"] == "news" and requests[0]["time_range"] == "week"
    assert [s.url for s in r.sources] == ["https://press.example.org/current"]
    assert r.sources[0].published == items[3]["publishedDate"]
    assert any("日期" in w for w in r.warnings)
    assert "发布日期" in r.guidance and "事件" in r.guidance


@pytest.mark.parametrize(
    ("message", "span"),
    [
        ("请查查最近一周的天文新闻", "week"),
        ("今天的科技新闻有哪些？", "day"),
        ("Space news in the last 7 days", "week"),
        ("What is the latest news on lunar exploration?", None),
        ("Open source news from the past month", "month"),
        ("上个月的新闻", None),
    ],
)
def test_public_news_query_preserves_explicit_relative_window(message, span):
    query = public_question(message)
    assert query.topic == "news" and query.freshness == span


@pytest.mark.parametrize(
    "message", ["How do I use a news feed?", "Python latest version", "新闻学是什么？"]
)
def test_general_subjects_and_news_feed_questions_stay_general(message):
    assert public_question(message).topic == "general"


async def test_news_uses_the_configured_brave_news_index_without_web_retry():
    calls = []

    def fetch(req):
        calls.append(req.url.path)
        assert req.url.params["freshness"] == "pw"
        assert req.headers["x-subscription-token"] == "key"
        result = dated_page(-3)
        return httpx.Response(
            200,
            json={
                "type": "news",
                "results": [
                    {
                        "title": result["title"],
                        "url": result["url"],
                        "description": result["content"],
                        "page_age": result["publishedDate"],
                    }
                ],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(fetch)) as http:
        report = await Research(Sources(http, brave="key")).search(
            Query(queries=["Robot Lab"], topic="news", freshness="week")
        )
    assert calls == ["/res/v1/news/search"]
    assert report.calls == 1 and report.sources[0].engines == ["brave"]


async def test_explicit_news_window_is_preserved_if_model_drops_it():
    from mewcode.web.assistant import Assistant, Chat, Model

    from .test_assistant import reply

    queries = []

    def handler(req):
        if req.url.host == "model.test":
            if not queries:
                return reply(None, call={"queries": ["Robot Lab"], "freshness": "year"})
            return reply("Robot Lab launches a new service [S1].")
        queries.append(req.url.params)
        return httpx.Response(200, json={"results": [dated_page(-1)]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        agent = Assistant(
            Model(http, "https://model.test/v1", "small", "", ""),
            Research(Sources(http, searxng="https://news.test")),
        )
        await agent.answer(Chat(message="Find Robot Lab news from the last 7 days."))
    assert queries
    assert all(
        p.get("categories") == "news" and p.get("time_range") == "week" for p in queries
    )


@pytest.mark.parametrize(
    "message",
    ["News from last month", "News from last year", "今日新闻和最近一周的新闻"],
)
def test_calendar_period_or_multiple_periods_do_not_force_a_rolling_filter(message):
    assert public_question(message).freshness is None


def test_news_source_dates_are_normalized_to_utc_and_invalid_suffix_rejected():
    from mewcode.web.research import published

    assert published("2024-06-13T00:30:00+08:00").isoformat() == "2024-06-12"
    assert published("Wed, 12 Jun 2024 22:30:00 -0400").isoformat() == "2024-06-13"
    assert published("2024-06-13not-a-date") is None
    assert published("2024-06-13").isoformat() == "2024-06-13"


async def test_latest_news_puts_recent_material_above_old_equally_relevant_results():
    def handler(_req):
        return httpx.Response(
            200,
            json={"results": [dated_page(-125, "history"), dated_page(-1, "new")]},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        r = await Research(Sources(http, searxng="https://index.test")).search(
            Query(queries=["Robot Lab"], topic="news", limit=1)
        )
    assert [s.url for s in r.sources] == ["https://press.example.org/new"]


@pytest.mark.parametrize(
    "prompt",
    [
        "請不要聯網，總結這篇今日新聞。",
        "無需搜尋，請翻譯最新新聞。",
        "只用我提供的文章总结最近一周的新闻。",
        "禁止访问互联网，提炼新闻要点。",
        "Summarize this news without web search.",
        "No internet access, use the news release below.",
        "Do not use the web for this news summary.",
        "Don't search for news, translate my text.",
    ],
)
def test_news_and_freshness_cannot_override_the_users_no_lookup_instruction(prompt):
    from mewcode.web.assistant import Chat, search_mode

    assert search_mode(Chat(message=prompt, search="required")) == "off"


def test_traditional_chinese_news_carries_the_same_time_window():
    from mewcode.web.assistant import Chat, search_mode

    prompt = "過去一週的醫院新聞有哪些？"
    assert search_mode(Chat(message=prompt)) == "required"
    query = public_question(prompt)
    assert query.topic == "news" and query.freshness == "week"
