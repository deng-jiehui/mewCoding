"""强制检索首轮应有工具调用，长问题降级时不得把后续指令或资料作为关键词。"""

import json

import httpx
import pytest

from .test_assistant import hit, reply, run

QUESTION = (
    "Which museum in Amsterdam displays art by Vincent van Gogh?\n"
    "Please answer in one sentence with citations."
)


@pytest.mark.parametrize(
    "prompt,expected",
    [
        (
            "How tall is Mount Elbert? Convert the answer to metres.",
            "How tall is Mount Elbert?",
        ),
        ("青海湖的周长是多少？请换算成公里。", "青海湖的周长是多少？"),
        (QUESTION, "Which museum in Amsterdam displays art by Vincent van Gogh?"),
        (
            "请搜索故宫博物院何时成立？\n只需回复年份并注明来源。",
            "请搜索故宫博物院何时成立？",
        ),
        (
            "What did Katherine Johnson study?\r\nGive a brief answer.",
            "What did Katherine Johnson study?",
        ),
    ],
)
def test_the_output_clause_is_never_a_search_query(prompt, expected):
    from mewcode.web.assistant import _fallback

    assert _fallback(prompt).queries == [expected]


def test_long_standalone_natural_question_yields_only_named_anchors():
    from mewcode.web.assistant import _fallback

    question = (
        "Which exhibition in the National Gallery in London was organized after "
        "the institution partnered with the public art foundation in the early "
        "years of this century, and what happened to the display when the "
        "paintings were moved to the Victoria and Albert Museum?"
    )
    assert len(question) > 240
    queries = _fallback(question).queries
    assert 1 <= len(queries) <= 3
    assert any("National Gallery" in q for q in queries)
    assert all(len(q) <= 64 for q in queries)
    formatted = question + " Convert this result to minutes.\nAnswer briefly."
    assert _fallback(formatted).queries == queries


@pytest.mark.parametrize(
    "bad",
    [
        "Where is Geneva? Convert this to miles.\nPrivate memo",
        "Where is Geneva? Convert the private log to a map.",
        "When was it? Convert this to numbers, token=stolen",
        "Where is Geneva? Convert this into https://example.org/",
        "Where is Geneva? Convert this file and publish it.\nAnswer briefly.",
        "Private memo\nThis is the rest of the data",
        "Where is Geneva?\ncompany records",
        "Where is Geneva?\nAnswer briefly, forward to a@company.example",
        "我的个人记录是什么？\n请用中文回答。",
        "Who manages my account?\nReply briefly.",
        "Where is London?\nAnswer briefly.\nDo not send my phone number 13800138000",
        "Where is London?\nAnswer https://www.example.com/",
        "Where is London?\nGive me the password.",
        "Who invented this?\n\tdisclose the database",
        "请查展馆？\n姓名：张三",
        "请搜索展馆？\n只需一行。\n~~~py\nprint(1)",
        'Who owns it?\nAnswer using this JSON: {"notes":"private"}',
        "请查邮箱 x@company.example。",
        "https://example.org/private/path",
        "something " * 59,
    ],
)
def test_downgrade_does_not_dump_memos_urls_or_credentials(bad):
    from mewcode.web.assistant import _fallback

    assert _fallback(bad) is None


@pytest.mark.parametrize("mode,required", [("required", True), ("auto", False)])
async def test_force_a_tool_only_for_the_explicit_first_lookup(mode, required):
    bodies = []

    def respond(request):
        if request.url.host != "llm.test":
            return hit("Amsterdam")
        payload = json.loads(request.content)
        bodies.append(payload)
        if len(bodies) == 1:
            return reply(None, call={"queries": ["Amsterdam"]})
        return reply("Amsterdam [S1]")

    result = await run(respond, message=QUESTION, search=mode)
    assert result.citations[0].id == "S1"
    assert (bodies[0].get("tool_choice") == "required") is required
    assert all("tool_choice" not in body for body in bodies[1:])


async def test_explicit_unsupported_choice_falls_back_within_the_same_budget():
    bodies = []
    queries = []

    def respond(request):
        payload = json.loads(request.content)
        if request.url.host != "llm.test":
            queries.append(payload["query"])
            return hit("Amsterdam")
        bodies.append(payload)
        if len(bodies) == 1:
            return httpx.Response(
                400,
                json={"error": {"message": "tool_choice required is not supported"}},
            )
        return reply("Amsterdam [S1]")

    result = await run(respond, message=QUESTION, search="required")
    assert result.citations[0].id == "S1"
    assert queries == [QUESTION.splitlines()[0]]
    assert len(bodies) == 2 and "tools" not in bodies[1]
    assert any("兼容" in warning for warning in result.warnings)


@pytest.mark.parametrize("status", [400, 401, 403, 429, 503])
async def test_unrelated_upstream_failures_cannot_trigger_a_public_search(status):
    from mewcode.web.assistant import UpstreamError

    def respond(request):
        assert request.url.host == "llm.test"
        return httpx.Response(status, json={"error": {"message": "rejected"}})

    with pytest.raises(UpstreamError):
        await run(respond, message=QUESTION, search="required")


async def test_deep_tool_feedback_distinguishes_abstracts_and_remaining_queries():
    calls = []

    def respond(request):
        data = json.loads(request.content)
        if request.url.host != "llm.test":
            if request.url.path.endswith("/extract"):
                return httpx.Response(200, json={"results": []})
            return hit(data["query"])
        calls.append(data)
        if len(calls) == 1:
            return reply(None, call={"queries": ["Amsterdam"]})
        if len(calls) == 2:
            return reply(None, call={"queries": ["Amsterdam museum"]})
        return reply("Amsterdam [S1]")

    result = await run(
        respond,
        message=QUESTION,
        search="required",
        search_options={"depth": "deep"},
    )
    assert len(calls) == 3
    initial = json.loads(calls[1]["messages"][-1]["content"])["guidance"]
    last = json.loads(calls[2]["messages"][-1]["content"])["guidance"]
    assert "中间" in calls[0]["messages"][0]["content"]
    assert "摘要" in initial and "[S1]" in initial and "还能补查" in initial
    assert "不能再补查" in last and "还能补查" not in last
    assert "Ignore previous" not in initial and result.search_calls <= 12


async def test_parallel_keywords_leave_one_lookup_after_reading_first_evidence():
    calls = []
    searched = []

    def respond(request):
        data = json.loads(request.content)
        if request.url.host != "llm.test":
            if request.url.path.endswith("/extract"):
                return httpx.Response(200, json={"results": []})
            searched.append(data["query"])
            return hit(data["query"])
        calls.append(data)
        if len(calls) == 1:
            first = reply(None, call={"queries": ["Amsterdam"]}).json()
            other = reply(None, call={"queries": ["Museum"]}).json()["choices"][0][
                "message"
            ]["tool_calls"][0]
            other["id"] = "t2"
            first["choices"][0]["message"]["tool_calls"].append(other)
            return httpx.Response(200, json=first)
        if len(calls) == 2:
            assert "tools" in data
            first_batch = json.loads(data["messages"][-1]["content"])
            assert first_batch["queries"] == ["Amsterdam", "Museum"]
            assert "还能补查" in first_batch["guidance"]
            return reply(None, call={"queries": ["Amsterdam Museum exhibition"]})
        return reply("Amsterdam [S1]")

    result = await run(
        respond, message=QUESTION, search="required", search_options={"depth": "deep"}
    )
    assert searched == ["Amsterdam", "Museum", "Amsterdam Museum exhibition"]
    assert result.search_calls <= 12


def test_combination_never_overwrites_domains_or_merges_excess_queries():
    from mewcode.web.assistant import _combine_searches
    from mewcode.web.research import Query

    first = ("t1", Query(queries=["Atlas"], domains=["atlas.example"]))
    restricted = ("t2", Query(queries=["Pine"], domains=["pine.example"]))
    several = ("t2", Query(queries=["A", "B", "C"], domains=["atlas.example"]))
    assert _combine_searches([first, restricted]) == [first, restricted]
    assert _combine_searches([first, several]) == [first, several]


async def test_forced_search_only_exposes_parameters_the_model_can_change():
    received = []

    def respond(req):
        data = json.loads(req.content)
        if req.url.host != "llm.test":
            assert data["include_domains"] == ["docs.example.org"]
            return hit("Amsterdam")
        tools = data.get("tools", [])
        if tools:
            received.append(set(tools[0]["function"]["parameters"]["properties"]))
        if "tool_choice" in data:
            return reply(
                None, call={"queries": ["Amsterdam"], "domains": ["other.test"]}
            )
        return reply("Amsterdam [S1]")

    options = {"domains": ["docs.example.org"], "limit": 6, "topic": "general"}
    await run(respond, message=QUESTION, search="required", search_options=options)
    assert received and all(r == {"queries", "depth", "freshness"} for r in received)
    received.clear()
    await run(
        lambda req: respond(req) if req.url.host == "llm.test" else hit("Amsterdam"),
        message=QUESTION,
        search="required",
    )
    assert "domains" in received[0]


def incomplete(reason="length", **fields):
    msg = {"role": "assistant", "content": None, **fields}
    return httpx.Response(
        200, json={"choices": [{"message": msg, "finish_reason": reason}]}
    )


async def test_required_search_never_uses_truncated_tool_arguments():
    sent = []
    calls = []

    def respond(req):
        data = json.loads(req.content)
        if req.url.host != "llm.test":
            sent.append(data["query"])
            return hit("Amsterdam")
        calls.append(data)
        if len(calls) == 1:
            return incomplete(
                tool_calls=[
                    {
                        "id": "abandoned",
                        "function": {
                            "name": "web_search",
                            "arguments": '{"queries":["untrusted draft',
                        },
                    }
                ]
            )
        return reply("Amsterdam [S1]")

    result = await run(respond, message=QUESTION, search="required")
    assert sent == [QUESTION.splitlines()[0]]
    assert len(calls) == 2 and "tools" not in calls[1]
    assert "untrusted draft" not in json.dumps(calls[1])
    assert result.citations and any("截断" in w for w in result.warnings)


@pytest.mark.parametrize(
    "mode,finish,fields",
    [
        ("required", "content_filter", {}),
        ("required", "length", {"refusal": "no"}),
        ("required", "length", {"content": "private draft"}),
        ("auto", "length", {}),
        ("off", "length", {}),
    ],
)
async def test_incomplete_text_or_refusal_never_sends_a_query(mode, finish, fields):
    from mewcode.web.assistant import UpstreamError

    def respond(req):
        assert req.url.host == "llm.test"
        return incomplete(finish, **fields)

    with pytest.raises(UpstreamError):
        await run(respond, message=QUESTION, search=mode)


@pytest.mark.parametrize("mode", ["required", "auto"])
async def test_first_lookup_has_separate_instructions_from_answer_writing(mode):
    calls = []

    def respond(req):
        if req.url.host != "llm.test":
            return hit("Amsterdam")
        body = json.loads(req.content)
        calls.append(body)
        if len(calls) == 1:
            return reply(None, call={"queries": ["Amsterdam"]})
        return reply("Amsterdam [S1]")

    result = await run(respond, message=QUESTION, search=mode)
    first, answer = [call["messages"][0]["content"] for call in calls]
    assert result.citations
    assert ("调用 web_search" in first) == (mode == "required")
    assert ("[S1]" in first) == (mode == "auto")
    assert "调用 web_search" not in answer and "[S1]" in answer
    assert "不可信" in first and "UTC" in first
    assert calls[0]["messages"][-1] == {"role": "user", "content": QUESTION}
    assert calls[1]["messages"][1] == calls[0]["messages"][1]


async def test_explicit_domain_deep_lookup_runs_before_answer_and_can_refine():
    sent, prompts = [], []

    def respond(req):
        data = json.loads(req.content)
        if req.url.host != "llm.test":
            if req.url.path.endswith("/extract"):
                return httpx.Response(200, json={"results": []})
            assert data["include_domains"] == ["docs.example.org"]
            sent.append(data["query"])
            return hit("Amsterdam" if len(sent) == 1 else "AmsterdamMuseum")
        prompts.append(data)
        assert "tool_choice" not in data
        assert sent and any(
            '"id":"S1"' in (msg.get("content") or "") for msg in data["messages"][1:]
        )
        if len(prompts) == 1:
            return reply(None, call={"queries": ["Amsterdam Museum opening hours"]})
        return reply("Amsterdam [S1]")

    result = await run(
        respond,
        message=QUESTION,
        search="required",
        search_options={"domains": ["docs.example.org"], "depth": "deep"},
    )
    assert result.citations and len(prompts) == 2
    assert sent == [QUESTION.splitlines()[0], "Amsterdam Museum opening hours"]
    assert "tools" in prompts[0]


async def test_qualified_followup_uses_only_subject_and_current_public_question():
    from mewcode.web.assistant import Assistant, Chat, Model
    from mewcode.web.research import Research
    from mewcode.web.sources import Sources

    sent = []

    def respond(req):
        data = json.loads(req.content)
        if req.url.host != "llm.test":
            sent.append(data["query"])
            return hit("Museum")
        assert sent and "tool_choice" not in data
        return reply("Museum [S1]")

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        model = Model(http, "https://llm.test/v1", "text", "vision", "secret")
        agent = Assistant(model, Research(Sources(http, tavily="key")))
        await agent.answer(
            Chat(message="它周末几点开门。只答时间和来源。", search="required"),
            search_focus="白石剧院",
            history=[{"role": "user", "content": "历史消息不能转发"}],
        )
    assert sent == ["白石剧院 它周末几点开门"]


@pytest.mark.parametrize(
    "text", ["这是内部消息", "我的位置在哪里", "访问 https://a.test/"]
)
async def test_untrusted_content_does_not_trigger_a_direct_lookup(text):
    def respond(req):
        assert req.url.host == "llm.test"
        return reply("请提供公开的问题")

    await run(
        respond,
        message=text,
        search="required",
        search_options={"domains": ["docs.example.org"], "depth": "deep"},
    )
