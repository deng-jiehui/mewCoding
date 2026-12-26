"""聚合结果与站内适配器共用同一页面时，重复返回不能挤掉独立资料。"""

import httpx

from mewcode.web.research import Query, Research
from mewcode.web.sources import Batch, Hit, Sources

ARTICLE = Hit("https://en.wikipedia.org/wiki/Oriole", "Oriole", "Oriole catalog")
PRIMARY = Hit("https://source.example.org/oriole", "Oriole", "Oriole catalog")


class Combined(Sources):
    async def fetch(self, name, text, query):
        if name == "wikipedia":
            return Batch([ARTICLE])
        return Batch([PRIMARY, ARTICLE])


async def test_specialist_duplicate_is_not_an_independent_vote():
    async with httpx.AsyncClient() as http:
        engine = Research(Combined(http, searxng="http://local", public=True))
        report = await engine.search(Query(queries=["Oriole catalog"]))
    assert [s.url for s in report.sources] == [PRIMARY.url, ARTICLE.url]
    assert set(report.sources[1].engines) == {"searxng", "wikipedia"}


async def test_specialist_only_and_encyclopedia_request_still_work():
    async with httpx.AsyncClient() as http:
        engine = Research(Combined(http, searxng="http://local", public=True))
        explicit = await engine.search(Query(queries=["Oriole Wikipedia"]))
        restricted = await engine.search(
            Query(queries=["Oriole catalog"], domains=["wikipedia.org"])
        )
        wiki = await Research(Combined(http, public=True)).search(
            Query(queries=["Oriole catalog"])
        )
    for report in [explicit, restricted, wiki]:
        assert report.sources[0].url == ARTICLE.url


async def test_each_subquestion_with_a_match_has_a_place_before_repeats():
    class Spread(Sources):
        async def fetch(self, name, text, query):
            if text.startswith("Oriole"):
                return Batch(
                    [
                        Hit(f"https://site{i}.example.org", text, text + f" page {i}")
                        for i in range(6)
                    ]
                )
            if name == "brave":
                return Batch(
                    [Hit("https://other.example.org", "Maple records", "Maple")]
                )
            return Batch([])

    async with httpx.AsyncClient() as http:
        engine = Research(Spread(http, searxng="http://local", brave="x"))
        query = Query(queries=["Oriole museum", "Maple catalog dates"], limit=2)
        report = await engine.search(query)
    assert [s.matched for s in report.sources] == [[1], [2]]
    assert not report.uncovered
    assert report.sources[1].host == "other.example.org"


async def test_multi_question_matches_can_share_one_result():
    class Single(Sources):
        async def fetch(self, name, text, query):
            return Batch(
                [Hit("https://example.org/hall", "Oriole at Maple", "Oriole Maple")]
            )

    async with httpx.AsyncClient() as http:
        report = await Research(Single(http, brave="x")).search(
            Query(queries=["Oriole", "Maple"], limit=1)
        )
    assert [s.matched for s in report.sources] == [[1, 2]]
    assert not report.uncovered


async def test_balanced_results_keep_a_second_independent_source_per_query():
    class Comparable(Sources):
        async def fetch(self, name, text, query):
            first = text.startswith("Oriole")
            label = text if first else "Maple"
            code = "a" if first else "b"
            return Batch(
                [
                    Hit(f"https://{code}{i}.example.org", label, label + str(i))
                    for i in range(5)
                ]
            )

    async with httpx.AsyncClient() as http:
        report = await Research(Comparable(http, brave="x")).search(
            Query(queries=["Oriole", "Maple museum"], limit=4)
        )
    assert sorted(s.matched for s in report.sources) == [[1], [1], [2], [2]]
