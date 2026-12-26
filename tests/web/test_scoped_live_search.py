"""站点补查通过已配置的搜索引擎完成，网页里的链接不触发网络请求。"""

import httpx
import pytest

from mewcode.web.research import Query, Research
from mewcode.web.sources import Sources


async def search(handler, *, budget=12, queries=None, domains=None, depth="deep"):
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        engine = Research(Sources(client, searxng="https://search.example.org"))
        return await engine.search(
            Query(
                queries=queries or ["Alpha manuals"],
                depth=depth,
                domains=domains or ["docs.example.org"],
                freshness="month",
            ),
            budget=budget,
        )


def page(host, text="Alpha user manuals"):
    return {"url": f"https://{host}/chapter", "content": text, "title": text}


async def test_missing_site_uses_one_scoped_request_and_retains_the_filter():
    requests = []

    def serve(req):
        assert req.url.host == "search.example.org"
        assert req.url.params["time_range"] == "month"
        assert req.url.params["format"] == "json"
        query = req.url.params["q"]
        requests.append(query)
        items = [page("docs.example.org.unrelated.test")]
        if query.startswith("site:"):
            items += [page("docs.example.org")]
        return httpx.Response(200, json={"results": items})

    answer = await search(serve)
    assert requests == ["Alpha manuals", "site:docs.example.org Alpha manuals"]
    assert answer.calls == len(answer.attempts) == 2
    assert answer.attempts[1].query == requests[1]
    assert [v.host for v in answer.sources] == ["docs.example.org"]
    assert answer.uncovered == []


@pytest.mark.parametrize(
    ("status", "budget", "depth", "host"),
    [
        (429, 12, "deep", "elsewhere.net"),
        (200, 1, "deep", "elsewhere.net"),
        (200, 12, "snippets", "elsewhere.net"),
        (200, 12, "deep", "help.docs.example.org"),
    ],
)
async def test_no_site_probe_when_unnecessary_or_unavailable(
    status, budget, depth, host
):
    def serve(req):
        assert not req.url.params["q"].startswith("site:")
        return httpx.Response(status, json={"results": [page(host)]})

    answer = await search(serve, budget=budget, depth=depth)
    assert answer.calls == 1


async def test_recheck_round_robin_and_shared_limit():
    requests = []

    def serve(req):
        q = req.url.params["q"]
        requests.append(q)
        urls = [page("ignored.example.org")]
        if q.startswith("site:a.example.org"):
            urls = [page("a.example.org", q.removeprefix("site:a.example.org "))]
        return httpx.Response(200, json={"results": urls})

    answer = await search(
        serve,
        budget=4,
        queries=["Alpha manuals", "Beta reference"],
        domains=["a.example.org", "b.example.org"],
    )
    assert requests == [
        "Alpha manuals",
        "Beta reference",
        "site:a.example.org Alpha manuals",
        "site:a.example.org Beta reference",
    ]
    assert answer.calls == 4
    assert {v.host for v in answer.sources} == {"a.example.org"}
    assert not answer.uncovered


async def test_site_operator_already_present_is_not_duplicated():
    def serve(req):
        return httpx.Response(200, json={"results": []})

    report = await search(serve, queries=["site:docs.example.org Alpha"])
    assert report.calls == 1
    assert report.uncovered == ["site:docs.example.org Alpha"]
