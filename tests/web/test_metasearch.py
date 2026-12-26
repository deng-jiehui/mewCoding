"""通用网页引擎的排序、局部故障和时间证据回归。"""

import httpx
import pytest

from mewcode.web.grounding import validate_answer
from mewcode.web.research import Query, Research
from mewcode.web.sources import Sources

from .test_grounding import doc


async def _report(results, *, outages=None, **query):
    def reply(request):
        assert request.url.params["format"] == "json"
        return httpx.Response(
            200, json={"results": results, "unresponsive_engines": outages or []}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as http:
        web = Research(Sources(http, searxng="https://search.example.org"))
        return await web.search(Query(**query))


@pytest.mark.parametrize(
    ("question", "host", "title", "body"),
    [
        (
            "Python asyncio TaskGroup documentation",
            "docs.python.org",
            "Coroutines and Tasks — Python Documentation",
            "asyncio.TaskGroup.create_task is available in Python.",
        ),
        (
            "国家博物馆 开放时间",
            "museum.example",
            "服务指南 - 中国国家博物馆",
            "开放时间为 09:00 至 17:00。",
        ),
    ],
)
async def test_upstream_top_result_not_buried_by_keyword_titles(
    question, host, title, body
):
    report = await _report(
        [
            {"url": f"https://{host}/page", "title": title, "content": body},
            {"url": "https://a.test/unrelated", "title": "无关", "content": "无关"},
            {"url": "https://b.test/guide", "title": question, "content": "广告"},
        ],
        queries=[question],
    )
    assert report.sources[0].host == host
    assert len(report.sources) == 2


async def test_post_filter_considers_later_pages_in_same_response():
    results = [
        {"url": f"https://host{i}.example/post", "content": "Python notes"}
        for i in range(12)
    ]
    results.append({"url": "https://docs.python.org/3/", "content": "Python docs"})
    report = await _report(
        results,
        queries=["Python"],
        domains=["python.org"],
        limit=1,
    )
    assert [item.host for item in report.sources] == ["docs.python.org"]
    assert report.calls == 1


@pytest.mark.parametrize("available", [True, False])
async def test_partial_engine_outage_is_not_reported_as_full_coverage(available):
    report = await _report(
        [{"url": "https://a.test/1", "content": "Python"}] if available else [],
        queries=["Python"],
        outages=[["engine", "do not display raw upstream diagnostic"]],
    )
    attempt = report.attempts[0]
    assert attempt.status == ("partial" if available else "error")
    assert attempt.unavailable == 1
    assert "未响应" in "".join(report.warnings)
    assert "diagnostic" not in report.model_dump_json()
    assert bool(report.sources) == available
    assert report.calls == 1


def test_hours_and_last_admission_are_checked_against_cited_passage():
    evidence = [doc("博物馆", "开放时间为 9:00—17:00，16:00 停止入馆。")]
    assert validate_answer("该馆开放时间为 09:00 到 17:00 [S1]。", evidence)
    assert validate_answer("该馆下午4点停止入馆 [S1]。", evidence)
    assert not validate_answer("该馆开到 17:30 [S1]。", evidence)
    assert not validate_answer("该馆晚上6点停止入馆 [S1]。", evidence)
    assert not validate_answer("该馆 17:00 停止入馆 [S1]。", evidence)
    assert not validate_answer("该馆 16:00 停止入馆。详见说明 [S1]。", evidence)


def test_release_introduced_in_is_distinct_from_documentation_version():
    evidence = [
        doc(
            "Python 3.14 documentation",
            "Added in version 3.11: asyncio.TaskGroup.",
        )
    ]
    assert validate_answer("asyncio.TaskGroup 在 Python 3.11 中加入 [S1]。", evidence)
    assert not validate_answer(
        "asyncio.TaskGroup 在 Python 3.12 中加入 [S1]。", evidence
    )
    assert not validate_answer(
        "asyncio.TaskGroup 在 Python 3.14 中加入 [S1]。", evidence
    )
    assert validate_answer("该文档适用于 Python 3.14 [S1]。", evidence)


def test_hour_not_confused_with_bullet_count_and_noon():
    evidence = [doc("示例", "13:30开放，下午 5:30 停止入馆。")]
    assert validate_answer("下午1点半开放 [S1]。", evidence)
    assert not validate_answer("上午5点半停止入馆 [S1]。", evidence)
    assert validate_answer("以下是3点建议 [S1]。", evidence)
