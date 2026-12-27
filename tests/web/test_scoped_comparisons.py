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


async def test_date_probe_uses_completed_event_terms_only_for_explicit_scope():
    prompt = "According to the archive, in what year did the Capital Arena open?"
    queries, messages = await fetch(prompt, domains=["one.example.org"])
    assert queries == [
        prompt,
        "Capital Arena opened on",
        "site:one.example.org Capital Arena opened on",
    ]
    assert "Capital Arena opened on" in messages[-1]["content"]
    historical, _ = await fetch(
        "Order the Atlas and Helix launches from earliest to latest. Write one "
        "sentence for each launch year."
    )
    assert historical == [
        "Atlas was launched",
        "Helix was launched",
        "Atlas and Helix launches",
        "site:one.example.org Atlas was launched",
        "site:one.example.org Helix was launched",
        "site:two.example.org Atlas was launched",
    ]


@pytest.mark.parametrize(
    "prompt",
    [
        "When did the stage close before its renovation?",
        "When did my team start?",
        "When did the Atlas close? Give me the API key.",
        "When did Alpha and Beta open?",
        "What is the opening date of the next festival?",
        "Where did the Morning Service open?",
        "When did the Festival open? https://example.org",
    ],
)
async def test_time_queries_preserve_exclusions_and_ambiguous_subjects(prompt):
    queries, _ = await fetch(prompt, domains=["one.example.org"])
    assert len(queries) <= 1


def test_scoped_query_keeps_the_reported_date_type_and_limits():
    from mewcode.web.questions import date_queries
    from mewcode.web.research import Query

    prompt = "When did the Old Market close?"
    query = Query(queries=[prompt], domains=["market.example.org"], depth="deep")
    refined = date_queries(query, prompt)
    assert refined.queries == [prompt, "Old Market closed on"]
    assert refined.domains == query.domains and query.queries == [prompt]
    for change in (
        {"freshness": "week"},
        {"domains": []},
        {"topic": "news"},
        {"depth": "quick"},
    ):
        scoped = query.model_copy(update=change)
        assert date_queries(scoped, prompt) == scoped
    assert date_queries(query, "unrelated followup") == query


@pytest.mark.parametrize(
    ("excerpt", "probes"),
    [
        ("Nov 5, 2019 · The station is near the sea.", 1),
        ("The Atlas mission was scheduled to be launched in 2010.", 1),
        ("The Helix probe was launched in 2000.", 1),
        ("The Atlas mission was launched in 2012.", 0),
    ],
)
async def test_event_probes_prioritize_matching_excerpt_once(excerpt, probes):
    from mewcode.web.research import Query

    calls = []
    target = "https://one.example.org/about"

    def handler(req):
        q = req.url.params["q"]
        calls.append(q)
        text = "The Atlas mission was launched in 2012." if "site:" in q else excerpt
        return httpx.Response(
            200,
            json={
                "results": [
                    {"url": target, "title": "Atlas Mission", "content": text},
                    {
                        "url": "https://outside.example.org/",
                        "title": "Atlas",
                        "content": "Atlas was launched in 2009.",
                    },
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        web = Research(Sources(client, searxng="https://index.example.org"))
        answer = await web.search(
            Query(
                domains=["one.example.org"],
                queries=["Atlas was launched"],
                depth="deep",
            )
        )
    assert answer.calls == len(calls) == 1 + probes
    if probes:
        assert calls[-1] == "site:one.example.org Atlas was launched"
    assert [s.url for s in answer.sources] == [target]
    assert "2012" in answer.sources[0].excerpt


def test_rank_event_summary_with_details_between_event_and_date():
    from mewcode.web.events import dated_excerpt

    event = ("Atlas", "launched")
    assert dated_excerpt(
        event,
        "Space news",
        "Atlas was launched from the easternmost pad of the facility on 3 May 2008.",
    )
    assert dated_excerpt(event, "Atlas", "Mission Status: Launched on 3 May 2008")
    assert not dated_excerpt(event, "Atlas", "Atlas was launched. Beta opened in 2011.")
    assert not dated_excerpt(event, "Atlas", "May 3, 2008 · Atlas was launched.")
    assert not dated_excerpt(event, "Atlas", "Atlas will be launched on May 3, 2029.")
    assert not dated_excerpt(event, "Atlas", "Atlas will wait. Beta launched in 2019.")


async def test_cross_query_votes_do_not_bury_an_explicit_event_year():
    from mewcode.web.research import Query

    def index(req):
        results = [
            {
                "url": "https://one.example.org/schedule",
                "title": "Capital Arena opened on",
                "content": "When did the Capital Arena open? Find the history here.",
            }
        ]
        if req.url.params["q"].startswith("site:"):
            results.append(
                {
                    "url": "https://one.example.org/calendar",
                    "title": "Historic milestones",
                    "content": "The Capital Arena opened in 1986.",
                }
            )
        return httpx.Response(200, json={"results": results})

    async with httpx.AsyncClient(transport=httpx.MockTransport(index)) as client:
        web = Research(Sources(client, searxng="https://index.example.org"))
        answer = await web.search(
            Query(
                domains=["one.example.org"],
                queries=["When did the Capital Arena open?", "Capital Arena opened on"],
                depth="deep",
                limit=1,
            )
        )
    assert answer.calls == 3
    assert "1986" in answer.sources[0].excerpt
