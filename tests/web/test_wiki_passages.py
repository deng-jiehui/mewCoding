"""正文读取不丢掉关键证据，也不绕过查询、来源和预算限制。"""

import httpx
import pytest

from mewcode.web.research import Query, Research
from mewcode.web.sources import Sources


@pytest.mark.parametrize(
    "title,query,lead,fact",
    [
        (
            "Oak Valley",
            "Oak Valley opening ceremony",
            "Oak Valley is a park.",
            "The opening ceremony took place on 9 May 1921.",
        ),
        (
            "青云山",
            "青云山游客中心票价",
            "青云山位于西部。",
            "游客中心票价每张十五元。",
        ),
    ],
)
async def test_preserve_identity_and_extract_late_fact(title, query, lead, fact):
    calls = []

    def receive(request):
        calls.append(request.url)
        params = request.url.params
        if request.url.path.endswith("/page"):
            return httpx.Response(
                200,
                json={"pages": [{"key": title, "title": title, "excerpt": lead}]},
            )
        assert params["titles"] == title
        text = lead
        if "exintro" not in params:
            assert params["exlimit"] == "1" and "exchars" not in params
            assert params["explaintext"] == "1"
            text = (
                lead
                + "\n"
                + "Very long article. " * 3000
                + "\n"
                + fact
                + "\n"
                + "z" * 3200
            )
        return httpx.Response(
            200, json={"query": {"pages": [{"title": title, "extract": text}]}}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(receive)) as http:
        engine = Research(Sources(http, public=True))
        params = Query(queries=[query], depth="deep")
        report = await engine.search(params, budget=3)
        assert report.calls == len(calls) == 3
        assert len({url.host for url in calls}) == 1
        assert len(report.sources) == 1
        evidence = report.sources[0]
        assert lead in evidence.excerpt and fact in evidence.excerpt
        assert evidence.kind == "passage" and len(evidence.excerpt) <= 1600
        calls.clear()
        limited = await engine.search(params, budget=2)
        assert len(calls) == limited.calls == 2
        assert limited.sources[0].excerpt == lead


async def test_skip_long_text_for_name_only_or_shallow_search():
    requests = []

    def receive(request):
        requests.append(request.url)
        page = {"key": "Orchid", "title": "Orchid", "excerpt": "Orchid is a flower."}
        if request.url.path.endswith("/page"):
            return httpx.Response(200, json={"pages": [page]})
        assert request.url.params["exintro"] == "1"
        page["extract"] = page["excerpt"]
        return httpx.Response(200, json={"query": {"pages": [page]}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(receive)) as http:
        engine = Research(Sources(http, public=True))
        first = await engine.search(Query(queries=["Orchid"], depth="deep"), budget=6)
        second = await engine.search(Query(queries=["Orchid flower"]))
        assert first.calls == 2 and second.calls == 1 and len(requests) == 3


@pytest.mark.parametrize("status", ["wrong_title", "offline", "no_detail"])
async def test_weak_intro_cannot_replace_relevant_search_hit(status):
    page = {
        "key": "Orchid",
        "title": "Orchid",
        "excerpt": "Orchid pollination needs a specific insect.",
    }

    def receive(request):
        if request.url.path.endswith("/page"):
            return httpx.Response(200, json={"pages": [page]})
        result = {"title": page["title"], "extract": "Orchid is a flower."}
        if "exintro" not in request.url.params:
            if status == "wrong_title":
                result = {"title": "Elsewhere", "extract": "pollination is unrelated"}
            if status == "offline":
                return httpx.Response(503)
        return httpx.Response(200, json={"query": {"pages": [result]}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(receive)) as http:
        engine = Research(Sources(http, public=True))
        report = await engine.search(
            Query(queries=["Orchid pollination"], depth="deep"), budget=12
        )
        assert report.sources[0].excerpt == page["excerpt"]
        assert report.sources[0].kind == "snippet"
        assert "unrelated" not in report.model_dump_json()
        assert report.calls == 3
        if status == "offline":
            assert any("原文读取失败" in s for s in report.warnings)


async def test_more_specific_page_wins_over_highly_ranked_name_collision():
    full = []

    def receive(request):
        params = request.url.params
        if request.url.path.endswith("/page"):
            keys = [
                "Ridge Lake 3",
                "History of Ridge Lake",
                "Ridge Lake 2",
                "Festival",
            ]
            return httpx.Response(
                200,
                json={
                    "pages": [
                        {"key": title, "title": title, "excerpt": "Ridge Lake park"}
                        for title in keys
                    ]
                },
            )
        if "exintro" not in params:
            full.append(params["titles"])
        return httpx.Response(200, json={"query": {"pages": []}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(receive)) as http:
        engine = Research(Sources(http, public=True))
        q = Query(queries=["Ridge Lake 2 festival"], depth="deep")
        report = await engine.search(q, budget=6)
        assert full == ["Ridge Lake 2"] and report.calls == 3


async def test_article_budget_is_shared_between_questions_and_not_before_name_match():
    full = []

    def receive(request):
        params = request.url.params
        if request.url.path.endswith("/page"):
            keys = ["Red Sun", "Sun"] if "Red Sun" in params["q"] else ["North Star"]
            return httpx.Response(
                200,
                json={
                    "pages": [
                        {"key": title, "title": title, "excerpt": title + " prize"}
                        for title in keys
                    ]
                },
            )
        if "exintro" not in params:
            full.append(params["titles"])
        return httpx.Response(200, json={"query": {"pages": []}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(receive)) as http:
        engine = Research(Sources(http, public=True))
        query = Query(queries=["Red Sun prize", "North Star prize"], depth="deep")
        result = await engine.search(query, budget=10)
        assert set(full) == {"Red Sun", "North Star"} and result.calls == 5


async def test_adequate_intro_and_unrelated_candidates_do_not_cost_more_calls():
    def receive(request):
        if request.url.path.endswith("/page"):
            return httpx.Response(
                200,
                json={
                    "pages": [
                        {"key": "Foxtrot", "title": "Foxtrot", "excerpt": "Foxtrot"}
                    ]
                },
            )
        assert "exintro" in request.url.params
        page = {"title": "Foxtrot", "extract": "Foxtrot opening season was in 1909."}
        return httpx.Response(200, json={"query": {"pages": [page]}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(receive)) as http:
        engine = Research(Sources(http, public=True))
        result = await engine.search(
            Query(queries=["Foxtrot opening season"], depth="deep")
        )
        assert result.calls == 2 and "1909" in result.sources[0].excerpt


def test_passage_limit_includes_end_of_last_window():
    from mewcode.web.passages import select_passage

    body = "x " * 120_000 + "late detail after the limit"
    assert select_passage(body, "start", {"detail"}) == "start"


def test_repeated_boilerplate_does_not_replace_unique_evidence():
    from mewcode.web.passages import select_passage

    body = "Menu venue tickets " * 6600 + "Venue tickets close on the solstice."
    passage = select_passage(body, "Venue.", {"tickets", "venue", "solstice"})
    assert "close on the solstice" in passage and len(passage) <= 1600
