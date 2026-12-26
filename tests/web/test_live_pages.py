"""精确页面探针和首页选择。所有固定网址仅供验收，不传入无约束检索。"""

import json

import httpx
import pytest

from .test_metasearch import _report


@pytest.mark.parametrize(
    "query,title",
    [
        ("红枫博物馆 官网", "红枫博物馆"),
        ("Juniper Lab official website", "Juniper Lab"),
        ("Official website of Juniper Lab", "Juniper Lab"),
    ],
)
async def test_explicit_homepage_intent_prefers_landing_page(query, title):
    rows = [
        {
            "url": "https://catalog.example/search.html?start=31",
            "title": title,
            "content": title + " 2024",
        },
        {
            "url": "https://catalog.example/articles/a",
            "title": title,
            "content": title + " archive",
        },
        {
            "url": "https://catalog.example/",
            "title": title,
            "content": title + " overview",
        },
    ]
    result = await _report(rows, queries=[query])
    assert result.sources[0].url == "https://catalog.example/"
    precise = await _report(rows, queries=[title + " archive"])
    assert precise.sources[0].url.endswith("/articles/a")


def test_page_score_rejects_similar_hosts_paths_and_pure_titles():
    from mewcode.web.check_pages import assess

    pages = [
        {
            "url": "https://local.gov.example/docs",
            "host": "local.gov.example",
            "excerpt": "detail",
        },
        {
            "url": "https://www.gov.example/doc",
            "host": "www.gov.example",
            "excerpt": "detail",
        },
        {
            "url": "https://elsewhere.example/docs",
            "host": "www.gov.example",
            "excerpt": "detail",
        },
        {
            "url": "https://www.gov.example/docs",
            "host": "www.gov.example",
            "excerpt": "  ",
        },
    ]
    row = {
        "sources": pages,
        "links": [{"url": "https://www.gov.example/docs/", "host": "www.gov.example"}],
    }
    expected = ("https://www.gov.example/docs",)
    assert assess(row, expected) == (0, 1)
    pages.append(
        {
            "url": "https://www.gov.example/docs/",
            "host": "www.gov.example",
            "excerpt": "detail",
        }
    )
    assert assess(row, expected) == (5, 0)


def test_online_check_uses_unrestricted_query_and_reports_access_failures():
    from mewcode.web.check_pages import PAGES, probe

    requests = []

    def serve(req):
        payload = json.loads(req.content)
        question, _ = PAGES[len(requests)]
        assert req.url.path == "/v1/search" and payload == {
            "queries": [question],
            "limit": 6,
        }
        requests.append(question)
        return httpx.Response(
            200,
            json={
                "attempts": [{"status": "error", "engine": "searxng"}],
                "calls": 1,
                "sources": [],
                "retrieved_at": "2026-01-02T03:04:05+00:00",
                "warnings": ["partial"],
            },
        )

    with httpx.Client(
        transport=httpx.MockTransport(serve), base_url="https://web.test"
    ) as client:
        result = probe(client)
    assert len(requests) == len(PAGES)
    assert result["unavailable"] == len(PAGES) and result["found"] == 0
    assert result["upstream"] == len(PAGES)
