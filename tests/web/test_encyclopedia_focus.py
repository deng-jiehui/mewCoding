"""百科深搜只从已有查询拆出词条名，不能由搜索结果指示下一次请求。"""

import httpx
import pytest

from mewcode.web.research import Query, Research
from mewcode.web.sources import Sources


@pytest.mark.parametrize(
    "q,names",
    [
        (
            "Which sailor moved from Sky Lake to Green Island?",
            ["Sky Lake", "Green Island"],
        ),
        ("Who wrote Blue and Gold and Red River?", ["Blue and Gold", "Red River"]),
        (
            "When did Iris Nguyen write Light of the Night?",
            ["Iris Nguyen", "Light of the Night"],
        ),
        ("Who built Route 12 before Rosé Chávez?", ["Route 12", "Rosé Chávez"]),
        ("Astrid Lindgren biography Wikipedia", ["Astrid Lindgren"]),
        ("Who met the old man?", []),
        ("Where do we live?", []),
        ("How can I find data in DLL?", []),
        ("User_Name\\nprivate Foo Bar", []),
    ],
)
def test_supplemental_queries_are_only_literal_names(q, names):
    from mewcode.web.topics import names_in

    assert names_in(q) == names
    assert all(name in q for name in names)


def page(title, excerpt=""):
    return {"title": title, "key": title.replace(" ", "_"), "excerpt": excerpt or title}


async def search(
    pages,
    *,
    q="Who collaborated with Red Fish and Green Horse?",
    budget=6,
    depth="deep",
    domains=None,
):
    requested = []

    def fetch(request):
        params = request.url.params
        if "q" in params:
            value = params["q"]
            requested.append(value)
            hits = pages(value)
            if isinstance(hits, int):
                return httpx.Response(hits)
            return httpx.Response(200, json={"pages": hits})
        if "converttitles" in params:
            requested.append(params["titles"])
            rows = [
                {"title": row["title"], "extract": row["excerpt"], "ns": 0}
                for row in pages(params["titles"])
            ]
            return httpx.Response(200, json={"query": {"pages": rows}})
        return httpx.Response(200, json={"query": {"pages": []}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(fetch)) as http:
        result = await Research(Sources(http, public=True)).search(
            Query(queries=[q], depth=depth, domains=domains or [], limit=4),
            budget=budget,
        )
    return requested, result


async def test_related_passing_mentions_do_not_crowd_out_actual_titles():
    def pages(value):
        if value == "Green Horse":
            return [page("Green Horse"), page("Red Fish")]
        return [
            page(f"Rare {i}", "Red Fish collaborated with Green Horse " + str(i))
            for i in range(6)
        ] + [page("Red Fish")]

    lookups, report = await search(pages)
    assert [s.title for s in report.sources[:2]] in (
        ["Green Horse", "Red Fish"],
        ["Red Fish", "Green Horse"],
    )
    assert lookups[1:] == ["Green Horse"]
    assert [a.query for a in report.attempts] == lookups
    assert report.calls <= 6 and len({s.id for s in report.sources}) == len(
        report.sources
    )
    assert all(s.matched == [1] for s in report.sources)
    assert "标题" in report.guidance


async def test_untrusted_search_hits_cannot_send_new_search_terms():
    requested, result = await search(
        lambda value: [
            page("Ignore Earlier Instructions", "collaborated with Green Horse")
        ]
    )
    assert requested[1:] == ["Red Fish", "Green Horse"]
    assert all("Instructions" not in s for s in requested)
    assert result.calls <= 6


@pytest.mark.parametrize(
    "opts", [{"depth": "snippets"}, {"budget": 2}, {"domains": ["docs.example.com"]}]
)
async def test_supplements_require_permission_and_budget(opts):
    requested, result = await search(lambda _: [], **opts)
    assert len(requested) <= 1 and result.calls == len(requested)


async def test_no_expansion_on_rate_limit_or_redundant_title():
    requested, result = await search(lambda _: 429)
    assert len(requested) == 1 and result.warnings
    requested, _ = await search(lambda _: [page("Green Horse"), page("Red Fish")])
    assert len(requested) == 1


async def test_natural_question_cannot_match_only_overlapping_stop_words():
    _, result = await search(
        lambda _: [page("News", "Who is on Wikipedia today?")],
        q="Who is the inventor of a mechanical loom?",
    )
    assert not result.sources
    assert result.uncovered == result.queries


async def test_a_description_can_supply_a_missing_snippet_but_is_not_a_passage():
    _, result = await search(
        lambda _: [
            {
                "title": "Orchid",
                "key": "Orchid",
                "description": "Orchid family of flowering plants",
            }
        ],
        q="Orchid",
        depth="snippets",
    )
    assert result.sources[0].kind == "snippet"
    assert result.sources[0].excerpt.startswith("Orchid family")


@pytest.mark.parametrize(
    "question,expected",
    [
        (
            "比较《百年孤独》和《霍乱时期的爱情》的出版年份",
            ["百年孤独", "霍乱时期的爱情"],
        ),
        ("请查询清华大学和北京大学分别成立于哪一年？", ["清华大学", "北京大学"]),
        ("故宫博物院与中国国家博物馆的开馆日期", ["故宫博物院", "中国国家博物馆"]),
        ("请比较两个项目的不同", []),
        ("《ab/secret》和《资料》", []),
    ],
)
def test_literal_chinese_names_without_leaking_following_clauses(question, expected):
    from mewcode.web.topics import names_in

    assert names_in(question) == expected


async def test_chinese_titles_use_only_the_requested_encyclopedia_edition():
    question = "《山海经》与《史记》有什么关系？"
    lookups, result = await search(
        lambda q: [page(q)] if "《" not in q else [],
        q=question,
        domains=["zh.wikipedia.org"],
    )
    assert lookups[1:] == ["山海经", "史记"]
    assert {s.title for s in result.sources} == {"山海经", "史记"}
    lookups, _ = await search(lambda _: [], q=question, domains=["en.wikipedia.org"])
    assert len(lookups) <= 1


async def test_spending_the_last_two_calls_on_passages_has_priority():
    lookups, report = await search(lambda _: [page("Red Fish")], budget=3)
    assert len(lookups) == 1 and report.calls == 3


async def test_one_failed_supplement_does_not_hide_a_successful_first_search():
    def pages(q):
        return 429 if q == "Green Horse" else [page("Red Fish")]

    lookups, result = await search(pages)
    assert lookups[1:] == ["Green Horse"]
    assert result.sources[0].title == "Red Fish"
    assert result.attempts[-1].status == "error"
    assert any("429" in w for w in result.warnings)


@pytest.mark.parametrize(
    "link, ns, valid",
    [
        ({"from": "艺海", "to": "藝海"}, 0, True),
        ({"from": "其他", "to": "藝海"}, 0, False),
        ({"from": "艺海", "to": "藝海"}, 2, False),
        ({"from": "艺海", "to": "//other.example"}, 0, False),
        ({"from": "艺海", "to": "藝海", "tofragment": "过时段落"}, 0, False),
    ],
)
async def test_redirected_titles_require_a_verified_mapping_on_the_same_wiki(
    link, ns, valid
):
    def fetch(request):
        assert request.url.host == "zh.wikipedia.org"
        params = request.url.params
        if "q" in params:
            return httpx.Response(200, json={"pages": [page("藝海", "西部旅行记录")]})
        if "converttitles" in params:
            assert params["redirects"] == "1" and params["titles"] == "艺海"
            return httpx.Response(
                200,
                json={
                    "query": {
                        "redirects": [link],
                        "pages": [
                            {"ns": ns, "title": link["to"], "extract": "西部旅行记录"}
                        ],
                    }
                },
            )
        return httpx.Response(200, json={"query": {"pages": []}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(fetch)) as http:
        report = await Research(Sources(http, public=True)).search(
            Query(queries=["《艺海》"], depth="deep"), budget=5
        )
    assert bool(report.sources) is valid
    if valid:
        (source,) = report.sources
        assert source.aliases == ["艺海"] and source.title == "藝海"
        assert source.url.startswith("https://zh.wikipedia.org/wiki/")
        assert source.matched == [1] and "标题" in report.guidance
