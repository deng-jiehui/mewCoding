"""多站公开比较可以把本轮的两个对象分别交给自建索引。"""

import json

import httpx
import pytest

from mewcode.web.assistant import Assistant, Chat, Model
from mewcode.web.research import Research
from mewcode.web.sources import Sources

from .test_assistant import reply


async def fetch(question, *, depth="deep", domains=None):
    searches, messages = [], []

    def handler(req):
        if req.url.host == "model.test":
            messages.extend(json.loads(req.content)["messages"])
            return reply("Alpha [S1].")
        q = req.url.params["q"]
        searches.append(q)
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "url": f"https://{host}/feed",
                        "title": q,
                        "content": "Alpha and Beta have event summaries.",
                    }
                    for host in ("one.example.org", "two.example.org")
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        agent = Assistant(
            Model(client, "https://model.test/v1", "small", "", "", tool_calling=False),
            Research(Sources(client, searxng="https://index.example.org")),
        )
        await agent.answer(
            Chat(
                message=question,
                search="required",
                search_options={
                    "domains": domains or ["one.example.org", "two.example.org"],
                    "depth": depth,
                },
            )
        )
    return searches, messages


@pytest.mark.parametrize(
    ("prompt", "expected"),
    [
        (
            "For the Alpha opening and Beta renovation, write a timeline. Cite each.",
            ["Alpha opening", "Beta renovation"],
        ),
        (
            "Order the Alpha and Beta publications from earliest to latest.",
            ["Alpha publications", "Beta publications"],
        ),
        (
            "请把蓝星科学馆开通和河岸纪念馆建立按先后排列。每件事各写一句。",
            ["蓝星科学馆开通", "河岸纪念馆建立"],
        ),
        (
            "请对比小河博物馆开放与蓝星艺术中心建成这两件事，分别列出年份。",
            ["小河博物馆开放", "蓝星艺术中心建成"],
        ),
    ],
)
async def test_scoped_public_comparisons_search_both_topics(prompt, expected):
    queries, messages = await fetch(prompt)
    assert queries[:2] == expected
    assert len(queries) <= 3
    assert "one.example.org" in messages[-1]["content"]
    assert "two.example.org" in messages[-1]["content"]


@pytest.mark.parametrize(
    "prompt",
    [
        "Who founded the Science and Technology Museum?",
        "Order the Alpha and Beta and Gamma publications from earliest to latest",
        "请查星河与山谷博物馆的建馆时间。",
        "For the Alpha opening and Beta renovation, my private token is 12345.",
        "请对比内部记录和山谷博物馆开通年份。",
    ],
)
async def test_do_not_split_ambiguous_or_private_queries(prompt):
    queries, _ = await fetch(prompt)
    if "private" in prompt or "内部" in prompt:
        assert not queries
    else:
        assert queries == [prompt]


async def test_open_search_and_single_site_keep_existing_input():
    message = "Compare the Alpha opening and Beta renovation by year."
    assert (await fetch(message, depth="snippets"))[0] == [message]
    assert (await fetch(message, domains=["one.example.org"]))[0] == [message]
