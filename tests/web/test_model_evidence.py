"""只有显式请求的临时问答才允许核对发送给模型的搜索证据。"""

import json

import httpx
import pytest

from .test_assistant import hit, reply
from .test_service import auth, client, make_app

TRACE = "/v1/chat?include_model_evidence=true"


async def test_trace_shows_the_model_input_even_when_the_answer_omits_it(tmp_path):
    actual = []

    def respond(request):
        if request.url.host != "llm.test":
            return hit()
        messages = json.loads(request.content)["messages"]
        tools = [m for m in messages if m["role"] == "tool"]
        if not tools and "tools" not in json.loads(request.content):
            return reply("没有联网。")
        if not tools:
            return reply(None, call={"queries": ["FastAPI"]})
        actual.append(json.loads(tools[0]["content"])["sources"])
        return reply("我无法确认。")

    body = {"message": "FastAPI", "temporary": True, "search": "required"}
    async with client(make_app(tmp_path, respond)) as c:
        normal = await c.post("/v1/chat", json=body, headers=auth())
        assert normal.status_code == 200
        assert "model_evidence" not in normal.json()
        res = await c.post(TRACE, json=body, headers=auth())
        assert res.status_code == 200 and not res.json()["citations"]
        assert len(actual) >= 2 and actual[-1]
        assert res.json()["model_evidence"] == actual[-1]
        assert not (await c.get("/v1/conversations", headers=auth())).json()
        disabled = {**body, "message": "请不要联网", "search": "off"}
        res = await c.post(TRACE, json=disabled, headers=auth())
        assert res.json()["model_evidence"] == []


async def test_trace_requires_authentication_and_temporary_mode(tmp_path):
    def forbidden(request):
        raise AssertionError("请求不应到达上游")

    async with client(make_app(tmp_path, forbidden)) as c:
        body = {"message": "FastAPI", "search": "required"}
        assert (await c.post(TRACE, json=body)).status_code == 401
        res = await c.post(TRACE, json=body, headers=auth())
        assert res.status_code == 422
        assert not (await c.get("/v1/conversations", headers=auth())).json()


@pytest.mark.parametrize("legacy", [True, False])
def test_only_store_fact_and_page_matches_without_confusing_them_with_citations(legacy):
    from mewcode.web.check_pages import PAGES, probe_answers

    def respond(req):
        assert req.url.params["include_model_evidence"] == "true"
        assert "docs.python.org" not in req.content.decode()
        data = {
            "answer": "无法确定",
            "citations": [],
            "search_calls": 1,
            "model_calls": 2,
            "search_status": "evidence",
            "warnings": [],
            "searched_at": "2026-07-07T08:09:10+00:00",
        }
        if not legacy:
            data["model_evidence"] = [
                {
                    "id": "S1",
                    "url": PAGES[0][1][0],
                    "host": "docs.python.org",
                    "excerpt": "PRIVATE_DIAGNOSTIC Python 3.11",
                    "kind": "snippet",
                }
            ]
        return httpx.Response(200, json=data)

    with httpx.Client(
        transport=httpx.MockTransport(respond), base_url="https://web.test"
    ) as http:
        report = probe_answers(http, model_evidence=True)
    assert report["input_known"] == (0 if legacy else 6)
    assert report["input_target"] == report["input_fact"] == (0 if legacy else 1)
    assert report["rows"][0]["input_fact"] is (None if legacy else True)
    assert report["joint"] == report["target_cited"] == 0
    assert "PRIVATE_DIAGNOSTIC" not in json.dumps(report)


async def test_two_searches_reuse_the_same_evidence_without_duplicates(tmp_path):
    actual = []
    tasks = ["FastAPI", "FastAPI docs"]

    def respond(request):
        if request.url.host != "llm.test":
            return hit("FastAPI" if tasks else "FastAPI-docs")
        messages = json.loads(request.content)["messages"]
        results = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
        actual.append([s for r in results for s in r["sources"]])
        if tasks:
            return reply(None, call={"queries": [tasks.pop(0)]})
        return reply("FastAPI supports async [S1]")

    body = {"message": "FastAPI", "temporary": True, "search": "required"}
    async with client(make_app(tmp_path, respond)) as c:
        res = await c.post(TRACE, json=body, headers=auth())
        assert res.status_code == 200 and not tasks
        assert [s["id"] for s in actual[-1]] == ["S1", "S2"]
        assert res.json()["model_evidence"] == actual[-1]


@pytest.mark.parametrize("model_calls, search_calls", [(None, 1), (0, 1), (2, 0)])
def test_reject_evidence_contradicting_model_or_search_receipts(
    model_calls, search_calls
):
    from mewcode.web.check_pages import check_answer

    with pytest.raises(ValueError, match="调用回执"):
        check_answer(
            2,
            {
                "answer": "",
                "citations": [],
                "model_evidence": [{}],
                "model_calls": model_calls,
                "search_calls": search_calls,
                "warnings": [],
            },
        )
