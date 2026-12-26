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


@pytest.mark.parametrize(
    "index,excerpt,expected",
    [
        (0, "Added in version 3.11", True),
        (0, "Added in version 3.110", False),
        (1, "HTTP 429 Too Many Requests", True),
        (1, "429 Too Many Redirects", False),
        (2, "a day on Jupiter takes 9.9 hours", True),
        (2, "a day takes 19.9 hours", False),
        (3, "stretching over 400 km²", True),
        (3, "stretching over 400 km", False),
        (4, "中国博物馆协会简介", None),
        (5, "开放入馆时间： 8:30", True),
        (5, "停止入馆 8:30", False),
        (6, "政策一览", None),
        (7, "星期一、三、四、日 上午10時至下午6時", True),
        (7, "晚上10時", False),
    ],
)
def test_check_target_page_terms(index, excerpt, expected):
    from mewcode.web.check_pages import fact_hit

    assert fact_hit(index, excerpt) is expected


def test_deep_request_does_not_embed_fact_or_target_and_only_scores_matched_page():
    from urllib.parse import urlsplit

    from mewcode.web.check_pages import PAGES, probe

    asks = []

    def route(req):
        data = json.loads(req.content)
        question, paths = PAGES[len(asks)]
        assert data == {"queries": [question], "limit": 6, "depth": "deep"}
        asks.append(question)
        unrelated = {
            "url": "https://www.example.org/",
            "host": "www.example.org",
            "excerpt": "3.11 9.9 hours 400 km2",
        }
        item = {
            "url": paths[0],
            "host": urlsplit(paths[0]).hostname,
            "excerpt": "HTTP 429 Too Many Requests",
            "kind": "passage",
        }
        return httpx.Response(
            200,
            json={
                "calls": 3,
                "attempts": [{"status": "ok", "engine": "searxng"}],
                "reads": [{"id": "S2", "calls": 2, "status": "passage"}],
                "sources": [unrelated, item],
                "retrieved_at": "2026-01-02T03:04:05+00:00",
                "warnings": [],
            },
        )

    with httpx.Client(
        transport=httpx.MockTransport(route), base_url="https://web.test"
    ) as client:
        result = probe(client, deep=True)
    assert result["found"] == len(PAGES)
    assert result["facts"] == 1 and result["fact_total"] == 6
    assert result["passages"] == 8 and result["reading_calls"] == 16
    assert "Too Many Requests" not in json.dumps(result)


@pytest.mark.parametrize(
    "text,url,passage,calls,joint",
    [
        ("9.9 hours [S1]", True, "Jupiter takes 9.9 hours", 1, True),
        ("9.9小时 [S1]", True, "Jupiter takes 9.9 hours", 1, True),
        ("9.9 hours [S1]", True, "Jupiter takes 9.9 hours", 0, False),
        ("9.9 hours [S2]", True, "Jupiter takes 9.9 hours", 1, False),
        ("9.9 hours [S1]", False, "Jupiter takes 9.9 hours", 1, False),
        ("9.9 hours [S1]", True, "Jupiter radius", 1, False),
        ("10 hours [S1]", True, "Jupiter takes 9.9 hours", 1, False),
    ],
)
def test_live_answer_requires_retrieval_and_actual_cited_text(
    text, url, passage, calls, joint
):
    from mewcode.web.check_pages import PAGES, check_answer

    source = {
        "url": PAGES[2][1][0] if url else "https://science.nasa.gov/earth/",
        "host": "science.nasa.gov",
        "id": "S1",
        "excerpt": passage,
        "kind": "passage",
    }
    result = check_answer(
        2,
        {
            "answer": text,
            "citations": [source],
            "searched_at": "2026-01-02T03:04:05+00:00" if calls else None,
            "search_calls": calls,
            "warnings": [],
        },
    )
    assert result["joint"] is joint
    assert "excerpt" not in result and "answer" not in result


def test_answer_probe_sends_only_six_temporary_public_questions():
    from mewcode.web.check_pages import probe_answers

    calls = []

    def route(req):
        assert req.url.path == "/v1/chat"
        body = json.loads(req.content)
        assert body["search"] == "required" and body["temporary"]
        assert body["search_options"] == {"depth": "deep", "limit": 6}
        assert "https://" not in body["message"]
        calls.append(body)
        if len(calls) == 3:
            return httpx.Response(502)
        return httpx.Response(
            200,
            json={
                "answer": "查不到",
                "search_calls": 1,
                "citations": [],
                "warnings": [],
                "searched_at": "2026-01-02T03:04:05+00:00",
            },
        )

    with httpx.Client(
        transport=httpx.MockTransport(route), base_url="https://web.test"
    ) as client:
        result = probe_answers(client)
    assert len(calls) == result["total"] == 6
    assert result["failed"] == 1 and result["joint"] == 0 and result["upstream"] == 5


def test_answer_probe_counts_200_without_search_evidence_separately():
    from mewcode.web.check_pages import probe_answers

    def route(req):
        return httpx.Response(
            200,
            json={
                "answer": "暂时无法核实",
                "search_status": "unavailable",
                "model_calls": 0,
                "search_calls": 1,
                "citations": [],
                "warnings": ["故障"],
                "searched_at": "2026-01-02T03:04:05+00:00",
            },
        )

    with httpx.Client(
        transport=httpx.MockTransport(route), base_url="https://web.test"
    ) as client:
        result = probe_answers(client)
    assert result["failed"] == 0 and result["unavailable"] == 6
    assert result["no_model"] == 6 and result["model_calls"] == 0
    assert result["upstream"] == 6 and result["joint"] == 0
