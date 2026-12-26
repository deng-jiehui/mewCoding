"""检索词和引用都需指向被问到的项目，避免把下游仓库的主要语言当成上游事实。"""

import json

import httpx
import pytest

from mewcode.web.research import Evidence
from mewcode.web.verify import QUESTIONS, supported

from .test_assistant import reply


def repo(slug, description, ident="S1"):
    return Evidence(
        id=ident,
        title=slug,
        url="https://github.com/" + slug,
        host="github.com",
        excerpt=description,
    )


def test_deployment_probe_does_not_grade_downstream_use_as_project_evidence():
    src = repo("somebody/py-fastapi-auth", "仓库主要语言 Python。Uses FastAPI.")
    data = {"answer": "FastAPI 使用 Python [S1]。", "citations": [src.model_dump()]}
    assert not supported(QUESTIONS[0], data)
    src = repo("fastapi/fastapi", "仓库主要语言 Python。Web framework.")
    data["citations"] = [src.model_dump()]
    assert supported(QUESTIONS[0], data)


@pytest.mark.parametrize(
    "question,name",
    [
        ("请查询 PyGraph 是用什么编程语言写的？", "PyGraph"),
        ("FastAPI 是用什么语言开发的？", "FastAPI"),
        ("Pandas 主要开发语言是什么？", "Pandas"),
        ("What programming language is FastAPI written in?", "FastAPI"),
        ("Which language is my_lib implemented in?", "my_lib"),
        ("How do I use FrameworkX to create a Python service?", ""),
        ("Compare the design of A and B", ""),
        ("请把文件内容翻译成中文", ""),
        ("跨语言开发的缺点是什么？", ""),
    ],
)
def test_identify_project_without_guessing_about_generic_topics(question, name):
    from mewcode.web.research import language_subject

    assert language_subject(question) == name


def test_separate_sources_cannot_supply_project_and_language_individually():
    from mewcode.web.grounding import issue

    app = repo("team/cache-demo", "仓库主要语言 Python。Uses RocketCache.")
    own = repo("cache/RocketCache", "仓库主要语言 Rust。Has Python bindings.", "S2")
    assert issue("RocketCache 用 Python 开发 [S1]。", [app], project="RocketCache")
    assert issue("Python [S1]。", [app], project="RocketCache")
    assert issue("Python [S1][S2]。", [app, own], project="RocketCache")
    assert not issue("Rust [S2]。", [app, own], project="RocketCache")
    assert not issue("该示例用 Python 和 RocketCache [S1]。", [app])


async def test_search_includes_primary_project_and_rejects_convenient_wrong_citation():
    from mewcode.web.assistant import Assistant, Chat, Model
    from mewcode.web.research import Research
    from mewcode.web.sources import Sources

    requests, turns = [], []

    def respond(request):
        if request.url.host == "api.github.com":
            q = request.url.params["q"]
            requests.append(q)
            primary = q == "RocketCache"
            slug = "team/RocketCache" if primary else "org/python-demo"
            entry = {
                "html_url": "https://github.com/" + slug,
                "full_name": slug,
                "description": "RocketCache"
                if primary
                else "Python demo using RocketCache",
                "language": "Rust" if primary else "Python",
            }
            return httpx.Response(200, json={"items": [entry]})
        if request.url.host.endswith("wikipedia.org"):
            return httpx.Response(200, json={"pages": []})
        turns.append(json.loads(request.content)["messages"])
        if len(turns) == 1:
            return reply(
                None, call={"queries": ["RocketCache framework written in Python"]}
            )
        if len(turns) == 2:
            report = json.loads(turns[-1][-1]["content"])
            assert report["sources"][0]["title"] == "team/RocketCache"
            return reply("RocketCache 使用 Python [S2]。")
        assert "项目" in turns[-1][-1]["content"]
        return reply("RocketCache 使用 Rust [S1]。")

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        agent = Assistant(
            Model(http, "https://llm.test/v1", "m", "", ""),
            Research(Sources(http, public=True)),
        )
        result = await agent.answer(
            Chat(
                message="RocketCache 是用什么语言开发的？",
                search="auto",
                search_options={"topic": "code"},
            )
        )
    assert requests[0] == "RocketCache"
    assert len(turns) == 3
    assert "Rust" in result.answer
    assert result.citations[0].title == "team/RocketCache"


@pytest.mark.parametrize("question", [QUESTIONS[0].question, QUESTIONS[1].question])
async def test_required_single_project_query_fetches_before_planning(question):
    from mewcode.web.assistant import Assistant, Chat, Model
    from mewcode.web.research import Research
    from mewcode.web.sources import Sources

    prompts, searches = [], []

    def handle(request):
        if request.url.host == "api.github.com":
            searches.append(request.url.params["q"])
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
        if request.url.host.endswith("wikipedia.org"):
            return httpx.Response(200, json={"pages": []})
        body = json.loads(request.content)
        prompts.append(body)
        assert "fastapi/fastapi" in str(body["messages"])
        assert "tools" not in body
        return reply("FastAPI is written in Python [S1].")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        agent = Assistant(
            Model(http, "https://llm.test/v1", "m", "", ""),
            Research(Sources(http, public=True)),
        )
        result = await agent.answer(Chat(message=question, search="required"))
    assert len(prompts) == 1 and searches == ["FastAPI"]
    assert result.citations[0].title == "fastapi/fastapi"


@pytest.mark.parametrize(
    "question",
    [
        "What language is Uno written in and how do I run it?",
        "AppX 是用什么语言写的？再说说团队发展。",
        "MyApp 是用什么语言写的，和 Other 比呢？",
    ],
)
def test_do_not_collapse_multi_topic_questions_to_a_single_lookup(question):
    from mewcode.web.research import language_subject

    assert not language_subject(question)
