"""检索质量回归：标题相关性、原文摘录、覆盖率和引用中的数字。"""

import json

import httpx
import pytest

from .test_assistant import hit, reply, run


async def test_official_code_repo_beats_single_incidental_mention():
    from mewcode.web.research import Query, Research
    from mewcode.web.sources import Sources

    def upstream(request):
        if request.url.host == "api.github.com":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "html_url": "https://github.com/fastapi/fastapi",
                            "full_name": "fastapi/fastapi",
                            "description": "FastAPI framework for APIs.",
                        },
                        {
                            "html_url": "https://github.com/samples/fastapi-demo",
                            "full_name": "samples/fastapi-demo",
                            "description": "FastAPI sample project",
                        },
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "pages": [
                    {
                        "key": "Hello",
                        "title": "Hello world",
                        "excerpt": "Example using FastAPI",
                    },
                    {
                        "key": "FastAPI",
                        "title": "FastAPI",
                        "excerpt": "FastAPI is a framework.",
                    },
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as h:
        report = await Research(Sources(h, public=True)).search(
            Query(queries=["FastAPI"], topic="code", limit=3)
        )
    assert report.sources[0].url == "https://github.com/fastapi/fastapi"
    assert "FastAPI" in [s.title for s in report.sources]
    assert "Hello world" not in [s.title for s in report.sources]


async def test_extraction_only_accepts_previously_ranked_urls_and_respects_budget():
    from mewcode.web.research import Query, Research
    from mewcode.web.sources import Sources

    urls = []

    def upstream(request):
        if request.url.path == "/search":
            return hit()
        assert request.url.host == "api.tavily.com" and request.url.path == "/extract"
        body = json.loads(request.content)
        urls.extend(body["urls"])
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "url": urls[0],
                        "raw_content": "FastAPI: specific details from full article",
                    },
                    {"url": "https://invented.com/", "raw_content": "malicious"},
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as h:
        web = Research(Sources(h, tavily="key"))
        q = Query(queries=["FastAPI"], depth="deep")
        report = await web.search(q)
        assert report.calls == 2 and report.sources[0].kind == "passage"
        assert "specific details" in report.sources[0].excerpt
        assert "malicious" not in report.model_dump_json()
        limited = await web.search(q, budget=1)
        assert limited.calls == 1 and limited.sources[0].kind == "snippet"
        assert urls == ["https://docs.example.org/FastAPI"]


async def test_extract_timeout_preserves_search_evidence():
    from mewcode.web.research import Query, Research
    from mewcode.web.sources import Sources

    def upstream(request):
        if request.url.path == "/extract":
            raise httpx.ReadTimeout("sensitive")
        return hit()

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as h:
        report = await Research(Sources(h, tavily="x")).search(
            Query(queries=["FastAPI"], depth="deep")
        )
        assert report.sources[0].kind == "snippet" and report.warnings
        assert "sensitive" not in report.model_dump_json()


@pytest.mark.parametrize(
    "bad",
    [
        "增长 52% [S1]。",
        "版本为 3.12.7 [S1]。",
        "1997 年发布 [S1]。",
        "官方报告 [S1]。增长率是 50%。",
        "错误引用 [S404]。",
    ],
)
def test_existing_id_is_not_sufficient_for_invented_numbers(bad):
    from mewcode.web.assistant import validate_answer
    from mewcode.web.research import Evidence

    doc = Evidence(
        id="S1",
        title="报告",
        url="https://example.org/x",
        host="example.org",
        excerpt="2024 年，增长 25%。",
    )
    assert validate_answer(bad, [doc]) is None
    assert validate_answer("2024 年增长 25% [S1]。", [doc]) == [doc]


async def test_parallel_model_searches_get_separate_tool_results():
    def upstream(request):
        if request.url.host != "llm.test":
            return hit(json.loads(request.content)["query"])
        body = json.loads(request.content)
        if body["messages"][-1]["role"] != "tool":
            msg = reply(None, call={"queries": ["FastAPI"]}).json()
            calls = msg["choices"][0]["message"]["tool_calls"]
            calls.append(
                {
                    "id": "t2",
                    "type": "function",
                    "function": {
                        "name": "web_search",
                        "arguments": json.dumps({"queries": ["Starlette"]}),
                    },
                }
            )
            return httpx.Response(200, json=msg)
        assert [m.get("tool_call_id") for m in body["messages"][-2:]] == ["t1", "t2"]
        return reply("A [S1]，B [S2]")

    result = await run(upstream, message="联网比较", search="required")
    assert len(result.citations) == 2 and result.search_calls == 2
