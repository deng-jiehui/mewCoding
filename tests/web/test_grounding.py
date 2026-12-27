"""复现公开检索中出现过的答对实体、引错网页和日期错配。"""

import json

import httpx
import pytest

from mewcode.web.assistant import validate_answer
from mewcode.web.research import Evidence, Query, Research
from mewcode.web.sources import Sources

from .test_assistant import reply, run

QUESTION = "FastAPI 是用什么语言开发的？"


def doc(
    title="FastAPI", excerpt="FastAPI is a web framework written in Python.", ident="S1"
):
    return Evidence(
        id=ident,
        title=title,
        url="https://docs.example.org/",
        host="docs.example.org",
        excerpt=excerpt,
    )


async def test_entity_specific_lookups_avoid_unrelated_wikipedia_and_preserve_question():
    requests = []

    def receive(request):
        requests.append(request.url.params["q"])
        if request.url.host == "api.github.com":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "html_url": "https://github.com/fastapi/fastapi",
                            "full_name": "fastapi/fastapi",
                            "description": "FastAPI framework for building APIs with Python.",
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "pages": [
                    {
                        "key": "网络应用程序",
                        "title": "网络应用程序",
                        "excerpt": "是用 Java 开发的本地应用程序，可以使用不同语言开发。",
                    },
                    {
                        "key": "FastAPI",
                        "title": "FastAPI",
                        "excerpt": "FastAPI is a framework for Python.",
                    },
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(receive)) as h:
        report = await Research(Sources(h, public=True)).search(
            Query(queries=[QUESTION], topic="code")
        )
    assert requests == ["FastAPI", "FastAPI"]
    assert report.queries == [QUESTION] and not report.uncovered
    assert report.sources[0].title == "fastapi/fastapi"
    assert [s.title for s in report.sources] == ["fastapi/fastapi", "FastAPI"]
    assert all(row.query == "FastAPI" and row.returned for row in report.attempts)


@pytest.mark.parametrize(
    "answer",
    [
        "FastAPI 是用 Java 开发的。[S1]",
        "Flask is written in Python [S1].",
        "故宫始建于1406年。[S1]",
        "数据显示样本有 180 万人 [S1]。",
        "首发日期为2025年2月1日 [S1]。",
        "FastAPI 用 Python 开发。它诞生于意大利的一个秘密实验室。[S1]",
    ],
)
def test_misattributed_entities_dates_amounts_and_uncited_claims_are_rejected(answer):
    s = doc(excerpt="FastAPI is a Python framework. 首发日期为2025年4月1日。")
    assert validate_answer(answer, [s]) is None


def test_citations_after_punctuation_and_evidence_assigned_per_claim():
    a, b = doc(), doc("Starlette", "Starlette is an ASGI toolkit.", "S2")
    assert validate_answer(
        "FastAPI 是用 Python 开发的。[S1] Starlette 支持 ASGI [S2]。", [a, b]
    ) == [a, b]
    assert (
        validate_answer(
            "FastAPI 是用 Python 开发的。[S2] Starlette 支持 ASGI [S1]。", [a, b]
        )
        is None
    )
    assert validate_answer(
        "故宫于 1420 年落成。[S1]", [doc("故宫", "故宮於1420年落成")]
    )
    assert validate_answer("发布于2025年4月1日。[S1]", [doc("报告", "2025-04-01 发布")])


async def test_correct_source_id_wrong_page_must_be_repaired():
    repairs = []

    def respond(request):
        if request.url.host != "llm.test":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "title": "FastAPI",
                            "content": "FastAPI 是基于 Python 构建的框架。",
                            "url": "https://docs.example.org/fastapi",
                        },
                        {
                            "title": "Starlette",
                            "content": "Starlette 是一个 ASGI 工具包。",
                            "url": "https://docs.example.org/starlette",
                        },
                    ]
                },
            )
        messages = json.loads(request.content)["messages"]
        if len(messages) == 2:
            return reply(None, call={"queries": ["FastAPI", "Starlette"]})
        if messages[-1]["role"] == "tool":
            return reply("FastAPI 使用 Python [S2]。")
        repairs.append(messages[-1]["content"])
        return reply("FastAPI 使用 Python [S1]。")

    result = await run(
        respond, message="比较 FastAPI 和 Starlette，核实语言", search="required"
    )
    assert len(repairs) == 1 and "实体" in repairs[0]
    assert result.citations[0].id == "S1" and "S2" not in result.answer


async def test_wiki_lead_extraction_separates_hosts_and_obeys_budget():
    visited = []

    def receive(request):
        visited.append(request.url)
        assert request.url.host in {"en.wikipedia.org", "zh.wikipedia.org"}
        if request.url.path.endswith("api.php"):
            assert (
                request.url.params["prop"] == "extracts"
                and request.url.params["explaintext"] == "1"
            )
            title = request.url.params["titles"]
            assert title in {"FastAPI", "故宫"}
            return httpx.Response(
                200,
                json={
                    "query": {
                        "pages": [
                            {"title": title, "extract": title + " 这是更完整的介绍"},
                            {"title": "Elsewhere", "extract": "忽略不相关的页面"},
                        ]
                    }
                },
            )
        title = "FastAPI" if request.url.host == "en.wikipedia.org" else "故宫"
        return httpx.Response(
            200,
            json={
                "pages": [{"key": title, "title": title, "excerpt": title + " 摘要"}]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(receive)) as h:
        web = Research(Sources(h, public=True))
        q = Query(queries=[QUESTION, "故宫"], depth="deep")
        result = await web.search(q, budget=4)
        assert result.calls == 4 == len(visited)
        assert len(result.sources) == 2
        assert all(
            s.kind == "passage" and "更完整" in s.excerpt for s in result.sources
        )
        assert "忽略不相关" not in result.model_dump_json()
        limited = await web.search(q, budget=2)
        assert limited.calls == 2 and all(s.kind == "snippet" for s in limited.sources)


async def test_github_programming_language_is_first_party_structured_evidence():
    def receive(request):
        if request.url.host == "api.github.com":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "html_url": "https://github.com/fastapi/fastapi",
                            "full_name": "fastapi/fastapi",
                            "description": "FastAPI framework",
                            "language": "Python",
                        }
                    ]
                },
            )
        return httpx.Response(200, json={"pages": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(receive)) as h:
        report = await Research(Sources(h, public=True)).search(
            Query(queries=[QUESTION], topic="code")
        )
    assert "Python" in report.sources[0].excerpt


@pytest.mark.parametrize(
    "response,budget,expected",
    [
        ("connect", 2, 2),
        ("timeout", 2, 2),
        ("timeout", 1, 1),
        (503, 2, 2),
        (429, 2, 1),
        (503, 1, 1),
    ],
)
async def test_budgeted_transient_retry_for_public_lookups(response, budget, expected):
    calls = []

    def receive(request):
        calls.append(request)
        if len(calls) == 1:
            if response == "timeout":
                raise httpx.ReadTimeout("private diagnostic")
            if response == "connect":
                raise httpx.ConnectError("private diagnostic")
            return httpx.Response(response)
        return httpx.Response(
            200,
            json={
                "pages": [
                    {
                        "key": "Python",
                        "title": "Python",
                        "excerpt": "Python is a language.",
                    }
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(receive)) as h:
        report = await Research(Sources(h, public=True)).search(
            Query(queries=["Python"]), budget=budget
        )
    assert len(calls) == report.calls == expected
    assert len(report.attempts) == expected and report.attempts[0].status == "error"
    assert bool(report.sources) == (expected == 2)
    assert "diagnostic" not in report.model_dump_json()
    if expected == 2:
        assert report.attempts[1].status == "ok" and not report.uncovered


@pytest.mark.parametrize(
    "names,expected",
    [
        ({"public": True}, 2),
        ({"searxng": "https://search.example.org"}, 1),
        ({"tavily": "key", "public": True}, 2),
        ({"tavily": "key"}, 1),
    ],
)
async def test_short_timeout_retry_only_for_the_sole_free_specialist(names, expected):
    seen = []

    def upstream(request):
        seen.append(request.url.host)
        raise httpx.ReadTimeout("secret detail")

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as h:
        report = await Research(Sources(h, **names)).search(
            Query(queries=["flask"], domains=["github.com"], topic="code")
        )
    assert report.calls == expected == len(seen)
    assert report.unavailable and "secret" not in report.feedback()
    if "public" in names and len(names) == 1:
        assert seen == ["api.github.com", "api.github.com"]


async def test_no_automatic_paid_retry_after_ambiguous_transport_failure():
    def down(request):
        raise httpx.ConnectError("down")

    async with httpx.AsyncClient(transport=httpx.MockTransport(down)) as h:
        report = await Research(Sources(h, tavily="x", brave="y", deepseek="z")).search(
            Query(queries=["Python"])
        )
    assert report.calls == 3 and not report.sources


@pytest.mark.parametrize(
    "body,correct,misleading",
    [
        (
            "故宮始建于永樂四年（1406年），永樂十八年（1420年）落成。",
            "故宫始建于1406年",
            "故宫始建于1420年",
        ),
        (
            "该标准于2023年发布，2025年生效。",
            "该标准于2025年生效",
            "该标准于2023年生效",
        ),
        (
            "The company was founded in 1999. It launched its product in 2007.",
            "Founded in 1999",
            "Founded in 2007",
        ),
    ],
)
def test_event_year_must_not_be_borrowed_from_another_event(body, correct, misleading):
    ref = doc("沿革", body)
    assert validate_answer(correct + " [S1]。", [ref])
    assert validate_answer(misleading + " [S1]。", [ref]) is None


def test_article_publication_timestamp_does_not_establish_event_date():
    ref = doc("沿革", "这座建筑位于北京。")
    ref.published = "2024-04-02"
    assert validate_answer("建筑始建于2024年。[S1]", [ref]) is None
    assert validate_answer("该文发表于2024年。[S1]", [ref])


def test_index_timestamp_cannot_support_event_year():
    items = [
        doc("Orion", "Dec 15, 2023 · Orion is a space probe currently in orbit."),
    ]
    assert not validate_answer("Orion was launched in 2023 [S1].", items)
    assert not validate_answer(
        "According to the article, Orion launched in 2023 [S1].", items
    )
    assert not validate_answer("据报道，该飞行器于2023年发射 [S1]。", items)
    assert validate_answer("The article appeared in 2023 [S1].", items)
    items[0].excerpt += " Orion was launched in 2023."
    assert validate_answer("Orion was launched in 2023 [S1].", items)


def test_short_years_and_terminal_periods_still_need_individual_support():
    items = [doc("Court history", "The court was established in 807 and moved in 813.")]
    assert not validate_answer("The court moved in 817 [S1].", items)
    assert not validate_answer("The court began in 807. It moved in 813 [S1].", items)
    assert validate_answer("The court moved in 813 [S1].", items)
    assert validate_answer("Version 1.123 [S1].", [doc("API", "Release 1.123.")])


@pytest.mark.parametrize(
    ("answer", "excerpt"),
    [
        (
            "No local architect was born in that year.",
            "There are several architects. No local architect was commissioned.",
        ),
        ("No current contract exists.", "A new service opened on Monday."),
        ("There were no delays.", "There were no injuries."),
        ("The crossing does not exist.", "The east dock does not exist."),
        ("This incident never happened.", "This incident was reported."),
        ("本周没有发生地震。", "本周收到报告。没有发生交通事故。"),
        ("本周未发生交通事故。", "各地报道汇总。"),
        ("该计划从未启动。", "该计划的启动时间尚待确认。"),
        ("不存在任何符合条件的球队。", "更新的球队名录。"),
        ("不存在連接兩岸的橋樑。", "本週公報。"),
        ("本周没有任何比赛。", "本周没有任何降雨。"),
        ("本轮搜索显示不存在任何比赛。", "本次搜索范围有限。"),
        ("There were no trains.", "There were no trainstations."),
        ("本周没有发生地震。", "本周没有发生。地震在此记录。"),
    ],
)
def test_unverified_absence_is_not_evidence_of_nonexistence(answer, excerpt):
    from mewcode.web.grounding import issue

    evidence = [doc("Archive", excerpt)]
    assert "否定" in issue(f"{answer} [S1]", evidence)
    assert not validate_answer(f"{answer} [S1]", evidence)


@pytest.mark.parametrize(
    "text",
    [
        "The crossing does not exist.",
        "There were no delays.",
        "No local architect was born in that year.",
        "本周没有发生地震。",
        "当月未发生交通事故。",
        "本周没有任何比赛。",
    ],
)
def test_explicit_negative_report_can_be_cited(text):
    cited = doc("Report", "Update. " + text + " Archive.")
    assert validate_answer(f"{text} [S1]", [cited]) == [cited]


@pytest.mark.parametrize(
    "text",
    [
        "No evidence was found in the available sources.",
        "No records were found in these sources.",
        "This information could not be verified.",
        "根据本轮资料无法确认是否发生。",
        "本次搜索未找到相关内容。",
        "本轮摘录没有提供日期。",
        "本轮资料没有任何相关证据。",
        "There is no information available in the search results.",
    ],
)
def test_scoped_uncertainty_is_not_an_absolute_negative(text):
    cited = doc("Report", "Details are pending.")
    assert validate_answer(f"{text} [S1]", [cited]) == [cited]
