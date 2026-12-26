"""明确限定到百科的多步问题，可在首批真实证据后补一次工具查询。"""

import json

import httpx
import pytest

from mewcode.web.assistant import Assistant, Chat, Model
from mewcode.web.research import Research
from mewcode.web.sources import Sources

from .test_assistant import reply


@pytest.mark.parametrize(
    "mode", ["refine", "unsupported", "ordinary", "unrelated", "short"]
)
async def test_only_linked_questions_request_a_second_encyclopedia_lookup(mode):
    lead = "Who became mayor five years after Clara Lopez retired?"
    if mode in {"ordinary", "short"}:
        lead = "When did Clara Lopez retire?"
    if mode == "short":
        lead += "\nGive only a short answer with citations."
    requests, prompts = [], []

    def serve(req):
        if req.url.host == "llm.test":
            body = json.loads(req.content)
            prompts.append(body)
            if mode in {"ordinary", "short"}:
                system = body["messages"][0]["content"]
                assert ("只输出所问的值" in system) == (mode == "short")
                assert "tool_choice" not in body
                return reply("1971 [S1]")
            if len(prompts) == 1:
                assert body["tool_choice"] == "required"
                assert body["messages"][-1]["role"] == "tool"
                assert "1971" in body["messages"][-1]["content"]
                if mode == "unsupported":
                    return httpx.Response(
                        400, json={"error": {"message": "tool_choice not supported"}}
                    )
                if mode == "unrelated":
                    return reply(None, call={"queries": ["Blue orchids"]})
                return reply(None, call={"queries": ["Clara Lopez mayor 1976"]})
            assert "tools" not in body
            if mode != "refine":
                return reply("资料不足 [S1]")
            return reply("Martin [S1] [S2]")
        assert req.url.host == "en.wikipedia.org"
        if req.url.path.endswith("api.php"):
            return httpx.Response(200, json={"query": {"pages": []}})
        query = req.url.params["q"]
        requests.append(query)
        title = "Martin" if "1976" in query else "Clara Lopez"
        summary = (
            "Martin became mayor in 1976."
            if title == "Martin"
            else "Clara Lopez retired in 1971."
        )
        return httpx.Response(
            200,
            json={
                "pages": [
                    {"key": title.replace(" ", "_"), "title": title, "excerpt": summary}
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
        agent = Assistant(
            Model(client, "https://llm.test/v1", "text", "", ""),
            Research(Sources(client, public=True)),
        )
        result = await agent.answer(
            Chat(
                message=lead,
                search="required",
                search_options={"depth": "deep", "domains": ["en.wikipedia.org"]},
            )
        )
    assert result.search_calls <= 12
    assert result.model_calls == (1 if mode in {"ordinary", "short"} else 2)
    assert "Blue orchids" not in requests
    assert requests.count("Clara Lopez mayor 1976") == int(mode == "refine")
    assert [s.id for s in result.citations] == (
        ["S1", "S2"] if mode == "refine" else ["S1"]
    )
