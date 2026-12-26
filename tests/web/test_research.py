"""从真实 HTTP 协议边界验证检索、融合、引用及故障降级。"""

import asyncio
import json

import httpx
import pytest
from pydantic import ValidationError


def fixtures(request):
    if request.url.host == "api.tavily.com":
        payload = json.loads(request.content)
        assert payload["search_depth"] == "advanced"
        assert request.headers["Authorization"] == "Bearer secret-t"
        return httpx.Response(
            200,
            json={
                "results": [
                    {"url": "https://blog.test/0", "title": "打折", "content": "广告"},
                    {
                        "url": "https://docs.python.org/3/?utm_medium=test#abc",
                        "title": "Python 官方文档",
                        "content": "解释 Python 的 asyncio 和用法",
                        "published_date": "2026-01-02",
                    },
                    {"url": "javascript:alert(1)", "content": "Python"},
                    {
                        "url": "https://blog.test/2",
                        "content": "Python asyncio event loop 教程",
                    },
                    {"url": "http://127.0.0.1/server", "content": "Python"},
                ]
            },
        )
    assert request.url.host == "api.search.brave.com"
    assert request.headers["X-Subscription-Token"] == "secret-b"
    assert "secret-t" not in str(request.headers)
    assert request.url.params["extra_snippets"] == "true"
    return httpx.Response(
        200,
        json={
            "web": {
                "results": [
                    {
                        "url": "https://docs.python.org/3/",
                        "title": "Python",
                        "description": "<b>Python</b> event loop",
                        "extra_snippets": ["asyncio examples"],
                    },
                    {
                        "url": "https://other.test/doc",
                        "description": "asyncio examples for Python 3",
                    },
                    {
                        "url": "https://blog.test/2?utm_source=brave",
                        "description": "Python asyncio event loop 教程",
                    },
                ]
            }
        },
    )


async def search(handler=fixtures, **kwargs):
    from mewcode.web.research import Query, Research
    from mewcode.web.sources import Sources

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        web = Research(Sources(http, tavily="secret-t", brave="secret-b"))
        return await web.search(Query(**kwargs))


async def test_fusion_ranking_metadata_coverage_and_canonicalization():
    result = await search(queries=["Python asyncio", "Python event loop"])
    top = result.sources[0]
    assert top.url == "https://docs.python.org/3/"
    assert set(top.engines) == {"tavily", "brave"}
    assert top.published == "2026-01-02"
    assert len({s.url for s in result.sources}) == len(result.sources)
    assert all(s.host != "127.0.0.1" and "<b>" not in s.excerpt for s in result.sources)
    assert top.id == "S1" and len(result.sources) == 3
    assert result.domains == 3 and result.calls == 4
    assert result.uncovered == []
    assert "secret-t" not in result.model_dump_json()


async def test_domain_filter_is_boundary_aware():
    def domains(request):
        return httpx.Response(
            200,
            json={
                "results": [
                    {"url": f"https://{host}/index", "content": "Python"}
                    for host in [
                        "badpython.org",
                        "python.org.bad.test",
                        "docs.python.org",
                        "python.org",
                    ]
                ]
            },
        )

    report = await search(domains, queries=["Python"], domains=["python.org"])
    assert {s.host for s in report.sources} == {"docs.python.org", "python.org"}
    assert all("bad" not in s.host for s in report.sources)


async def test_concurrent_partial_outage_returns_actionable_feedback():
    active = peak = 0

    async def timed(request):
        nonlocal active, peak
        active += 1
        peak = max(active, peak)
        try:
            await asyncio.sleep(0.01)
            if request.url.host == "api.tavily.com":
                return httpx.Response(429, text="secret-t")
            return fixtures(request)
        finally:
            active -= 1

    report = await search(timed, queries=["Python", "unmatchedword"])
    assert 2 <= peak <= 4
    assert report.sources and report.uncovered == ["unmatchedword"]
    assert "429" in str(report.warnings)
    assert report.guidance and "secret-t" not in report.model_dump_json()


async def test_failure_or_empty_never_yields_fake_sources():
    def fail(request):
        if request.url.host == "api.tavily.com":
            raise httpx.ReadTimeout("secret-t")
        return httpx.Response(200, text="invalid")

    report = await search(fail, queries=["abcdef"])
    assert report.uncovered == ["abcdef"] and len(report.warnings) >= 2
    assert not report.sources and report.guidance
    assert "secret" not in report.model_dump_json()


async def test_date_filters_sent_and_existing_old_evidence_removed():
    def dates(request):
        if request.method == "POST":
            assert json.loads(request.content)["time_range"] == "week"
        else:
            assert request.url.params["freshness"] == "pw"
        return fixtures(request)

    report = await search(dates, queries=["Python"], freshness="week")
    assert all(s.published != "2026-01-02" for s in report.sources)
    assert any("日期" in w for w in report.warnings)


async def test_bounded_context_valid_json_for_chinese_and_duplicates():
    def flood(request):
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "url": f"https://site{i}.test/x",
                        "title": "检索" + str(i),
                        "content": f"检索{i}" + "多源搜索" * 1000,
                    }
                    for i in range(15)
                ]
            },
        )

    report = await search(flood, queries=["检索", " 检索 "], limit=10)
    assert 1 <= len(report.sources) <= 10 and report.calls == 2
    assert len(report.model_dump_json().encode()) <= 30000
    assert len({s.id for s in report.sources}) == len(report.sources)


@pytest.mark.parametrize(
    "bad",
    [
        {"queries": [" "]},
        {"queries": ["api_key=confidential"]},
        {"queries": ["a", "b", "c", "d"]},
        {"queries": ["a\nb"]},
        {"queries": ["a"], "domains": ["127.0.0.1"]},
        {"queries": ["a"], "endpoint": "https://other.invalid"},
    ],
)
def test_untrusted_arguments_rejected(bad):
    from mewcode.web.research import Query

    with pytest.raises(ValidationError):
        Query(**bad)
