"""公开多跳问题的答案、召回、引用、权限和复判分开检查。"""

import json

import httpx
import pytest

from mewcode.config import Config
from mewcode.evaluation.horizon import frames

A = "https://en.wikipedia.org/wiki/First_Article"
B = "https://en.wikipedia.org/wiki/Second_Article"
OTHER = "https://en.wikipedia.org/wiki/Unrelated"
CASE = frames.Question(83, "Find the name.", "Amber", (A, B))


def example(answer="Amber [S1][S2]."):
    return {
        "id": 83,
        "answer": answer,
        "sources": {"S1": A, "S2": B, "S3": OTHER},
        "citations": {"S1": A, "S2": B},
        "calls": [1, 2],
        "status": 200,
        "web": [200, 200, 200],
        "elapsed": 1.2,
    }


def test_score_separates_exact_answer_and_both_pieces_of_evidence():
    row = example("**AMBER** [S1] [S2].")
    result = frames.summarize([CASE], [row])
    assert result["passed"] == result["exact"] == result["total"] == 1
    assert result["retrieved"] == result["cited"] == result["references"] == 2
    assert result["requests"] == 2 and result["web_calls"] == 3
    for answer in (
        "Amberstone [S1] [S2]",
        "Not Amber [S1] [S2]",
        "Amber or Ruby [S1] [S2]",
    ):
        assert frames.summarize([CASE], [example(answer)])["exact"] == 0

    row = example("Amber [S1][S3]")
    row["citations"] = {"S1": A, "S3": OTHER}
    result = frames.summarize([CASE], [row])
    assert result["retrieved"] == 2 and result["cited"] == 1
    assert result["passed"] == 0 and result["exact"] == 1

    row = example("Amber [S1]")
    row["sources"] = row["citations"] = {"S1": A}
    result = frames.summarize([CASE], [row])
    assert result["retrieved"] == result["cited"] == 1
    assert not result["passed"]


def test_unavailable_is_distinct_from_no_results():
    row = example("证据不足")
    row.update(sources={}, citations={}, web=[0, 502])
    result = frames.summarize([CASE], [row])
    assert result["unavailable"] == 1 and not result["passed"]
    row["web"] = [200]
    assert frames.summarize([CASE], [row])["unavailable"] == 0


@pytest.mark.parametrize(
    "field,value",
    [
        ("id", 82),
        ("calls", [1, 3]),
        ("calls", [1, 2, 3, 4, 5]),
        ("sources", {"S1": OTHER, "S2": B}),
        ("citations", {"S2": B}),
        (
            "sources",
            {"S1": A, "S2": B, "S3": "https://en.wikipedia.org.invalid/wiki/A"},
        ),
        ("web", [200] * 13),
        ("calls", []),
        ("web", [503]),
        ("elapsed", -5),
    ],
)
def test_untrusted_or_mismatched_artifacts_rejected(field, value):
    row = example()
    row[field] = value
    with pytest.raises(ValueError):
        frames.summarize([CASE], [row])


def test_dataset_requires_the_pinned_digest(tmp_path):
    path = tmp_path / "test.tsv"
    path.write_text("invalid")
    with pytest.raises(ValueError):
        frames.select(path, "dev")


async def test_live_request_never_forwards_authentication_to_wikipedia():
    seen = []

    def send(req):
        seen.append(req)
        return httpx.Response(200, json={"pages": []})

    cfg = Config("openai", "local", "http://127.0.0.1:1234/v1", "local-secret")
    async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as client:
        bridge = frames.Live(cfg, client, 4, client)
        req = httpx.Request(
            "GET",
            "https://en.wikipedia.org/w/rest.php/v1/search/page?q=abc",
            headers={
                "Authorization": "Bearer TEST",
                "Cookie": "private",
                "User-Agent": "Search",
            },
        )
        await bridge(req)
        assert (
            len(seen) == 1
            and "authorization" not in seen[0].headers
            and "cookie" not in seen[0].headers
        )
        with pytest.raises(ValueError):
            await bridge(httpx.Request("GET", "https://example.org/w/api.php"))
        with pytest.raises(ValueError):
            await bridge(httpx.Request("GET", "https://en.wikipedia.org/wiki/Anything"))
        assert len(seen) == 1


async def test_no_gold_in_outbound_request_and_roundtrip_regrade(tmp_path, monkeypatch):
    cfg = Config("openai", "local", "http://127.0.0.1:1234/v1", "local-secret")
    monkeypatch.setattr(frames, "select", lambda _a, _b: [CASE])
    out = tmp_path / "archive"
    seen = []

    def model(req):
        body = json.loads(req.content)
        seen.append(body)
        if len(seen) == 1:
            msg = {
                "tool_calls": [
                    {
                        "id": "one",
                        "type": "function",
                        "function": {
                            "name": "web_search",
                            "arguments": json.dumps({"queries": ["jewels article"]}),
                        },
                    }
                ]
            }
        else:
            msg = {"content": "Amber [S1] [S2]."}
        msg["role"] = "assistant"
        finish = "tool_calls" if "tool_calls" in msg else "stop"
        return httpx.Response(
            200, json={"choices": [{"message": msg, "finish_reason": finish}]}
        )

    def public(req):
        assert "authorization" not in req.headers
        assert "Amber" not in str(req.url)
        if req.url.path.endswith("api.php"):
            return httpx.Response(200, json={"query": {"pages": []}})
        return httpx.Response(
            200,
            json={
                "pages": [
                    {
                        "title": title,
                        "key": title.replace(" ", "_"),
                        "excerpt": title
                        + " explains how jewels can be made from Amber.",
                    }
                    for title in ("First Article", "Second Article")
                ]
            },
        )

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(model)) as lm,
        httpx.AsyncClient(transport=httpx.MockTransport(public)) as wiki,
    ):
        result = await frames.run(cfg, "dev", tmp_path, out, lm, wiki, 4)
    prompt = json.dumps(seen[0])
    assert (
        CASE.prompt in prompt
        and CASE.answer not in prompt
        and "First_Article" not in prompt
    )
    assert result["passed"] == 1 and result == frames.replay(out, tmp_path)
    assert "local-secret" not in str([p.read_text("utf-8") for p in out.glob("*.json")])
    from mewcode.evaluation.horizon import study

    spec = {
        "schema": 1,
        "trials": [{"kind": "frames", "label": "百科实网", "archive": "archive"}],
    }
    (tmp_path / "study.json").write_text(json.dumps(spec))
    assert study.build(tmp_path, tmp_path / "report", frames_data=tmp_path)
    page = (tmp_path / "report/report.html").read_text("utf8")
    assert "参考页召回" in page and "百科实网" in page
    (out / "results.json").write_text("{}")
    with pytest.raises(ValueError):
        frames.replay(out, tmp_path)


@pytest.mark.parametrize(
    "url,limit",
    [
        ("https://external.example/v1", 4),
        ("http://localhost.example/v1", 4),
        ("http://user:token@127.0.0.1/v1", 4),
        ("http://localhost/v1?x=1", 4),
        ("http://localhost/v1", 3),
    ],
)
async def test_public_trial_refuses_remote_models_and_budget_changes(
    tmp_path, monkeypatch, url, limit
):
    monkeypatch.setattr(frames, "select", lambda *_: [CASE])
    cfg = Config("openai", "model", url, "x")
    with pytest.raises(ValueError):
        await frames.run(cfg, "dev", tmp_path, tmp_path / "out", None, None, limit)
    assert not (tmp_path / "out").exists()


def test_blind_questions_are_disjoint_and_bound_to_the_manifest():
    main = set(frames.SPLITS["dev"]) | set(frames.SPLITS["holdout"])
    blind = frames.SPLITS["blind"]
    assert not set(blind) & main
    assert len(set(blind)) == len(blind) == 4
    assert frames._meta("trial", "blind", 16)["ids"] == [320, 488, 568, 814]


def test_blind_selection_uses_only_format_and_id_not_model_results():
    def record(identifier, **kwargs):
        return {
            "": str(identifier),
            "wikipedia_link_1": A,
            "wikipedia_link_2": B,
            "wikipedia_link_3": "",
            "Prompt": "What is the title of the most popular biography about the inventor?",
            "Answer": "Amber",
            **kwargs,
        }

    rows = [
        record(708),
        record(493),
        record(670),
        record(3, Answer="Unknown"),
        record(777, wikipedia_link_3=OTHER),
        record(55, Answer="What"),
        record(72, wikipedia_link_2=A),
        record(10, Answer="Inventor"),
        record(111, wikipedia_link_2=B + "?q=yes"),
        record(331),
        record(500),
        record(85),
        record(99),
        record(100),
    ]
    eligible = {708, 331, 500, 85, 99, 100}
    selected = frames.blind_order(rows)
    assert set(selected) == eligible
    assert frames.blind_order(reversed(rows)) == selected


async def test_web_failure_before_first_model_reply_is_an_explicit_interruption(
    tmp_path, monkeypatch
):
    pytest.importorskip("fastapi")
    cases = [
        frames.Question(83, "What is the capital of Canada?", "Ottawa", (A, B)),
        frames.Question(84, "What is the capital of Spain?", "Madrid", (A, B)),
    ]
    monkeypatch.setattr(frames, "select", lambda *_: cases)

    def model(_request):
        pytest.fail("未取到资料时不应调用模型")

    def failed(request):
        raise httpx.ConnectError("private error detail", request=request)

    cfg = Config("openai", "local", "http://127.0.0.1:1234/v1", "local-secret")
    out = tmp_path / "incomplete"
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(model)) as client,
        httpx.AsyncClient(transport=httpx.MockTransport(failed)) as wiki,
    ):
        with pytest.raises(ValueError, match="未产生模型请求"):
            await frames.run(cfg, "dev", tmp_path, out, client, wiki, 8)
    assert not (out / "results.json").exists()
    metadata = json.loads((out / "interrupted.json").read_text("utf-8"))
    assert metadata["id"] == 83 and metadata["reason"] == "unavailable"
    assert metadata["requests"] == 0 and 0 < metadata["web_calls"] <= 12
    assert "private error detail" not in str(metadata)
    rows = json.loads((out / "turns.json").read_text("utf-8"))
    assert len(rows) == 1 and not rows[0]["calls"]


@pytest.mark.parametrize(
    ("status", "finish"), [(200, "length"), (503, "upstream-secret")]
)
async def test_interruption_separates_api_and_model_status_without_content(
    tmp_path, monkeypatch, status, finish
):
    pytest.importorskip("fastapi")
    monkeypatch.setattr(frames, "select", lambda *_: [CASE])

    def model(req):
        assert json.loads(req.content)["max_tokens"] == 300
        return httpx.Response(
            status,
            json={
                "choices": [
                    {
                        "finish_reason": finish,
                        "message": {
                            "role": "assistant",
                            "reasoning_content": "not-for-output",
                            "content": None,
                        },
                    }
                ],
                "usage": {"completion_tokens": 300},
            },
        )

    def wiki(_req):
        return httpx.Response(
            200,
            json={
                "pages": [
                    {
                        "title": "First Article",
                        "key": "First_Article",
                        "excerpt": "First Article explains how jewels are made.",
                    }
                ]
            },
        )

    cfg = Config("openai", "local", "http://localhost:1234/v1", "local-secret")
    out = tmp_path / "failed"
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(model)) as lm,
        httpx.AsyncClient(transport=httpx.MockTransport(wiki)) as web,
    ):
        with pytest.raises(ValueError, match="不能配对"):
            await frames.run(cfg, "dev", tmp_path, out, lm, web, 4)
    assert not (out / "results.json").exists()
    details = json.loads((out / "interrupted.json").read_text("utf-8"))
    assert details["status"] == 502 and details["id"] == CASE.number
    last = details["model_attempts"][-1]
    assert last["http"] == status
    if status == 200:
        assert last["finish"] == "length" and last["tokens"] == 300
        assert last["reasoning_only"] is True
    for word in ("local-secret", "upstream-secret", "not-for-output"):
        assert word not in str(details)


async def test_in_process_bridge_preserves_local_model_capabilities(
    tmp_path, monkeypatch
):
    pytest.importorskip("fastapi")
    monkeypatch.setattr(frames, "select", lambda *_: [CASE])
    cfg = Config("openai", "qwen3.5-4b", "http://127.0.0.1:1234/v1", "local-secret")
    calls = []

    def model(req):
        body = json.loads(req.content)
        calls.append(body)
        if (
            len(calls) == 1
            and "role" in body["messages"][-1]
            and body["messages"][-1]["role"] == "user"
        ):
            msg = {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "first",
                        "type": "function",
                        "function": {
                            "name": "web_search",
                            "arguments": json.dumps({"queries": ["jewels article"]}),
                        },
                    }
                ],
            }
            reason = "tool_calls"
        elif not body.get("chat_template_kwargs"):
            msg = {
                "role": "assistant",
                "content": None,
                "reasoning_content": "hidden draft",
            }
            reason = "length"
        else:
            msg = {"role": "assistant", "content": "Amber [S1] [S2]"}
            reason = "stop"
        return httpx.Response(
            200, json={"choices": [{"message": msg, "finish_reason": reason}]}
        )

    def public(req):
        if req.url.path.endswith("api.php"):
            return httpx.Response(200, json={"query": {"pages": []}})
        return httpx.Response(
            200,
            json={
                "pages": [
                    {
                        "title": name,
                        "key": name.replace(" ", "_"),
                        "excerpt": name + " describes jewels made from Amber.",
                    }
                    for name in ("First Article", "Second Article")
                ]
            },
        )

    out = tmp_path / "retry"
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(model)) as lm,
        httpx.AsyncClient(transport=httpx.MockTransport(public)) as wiki,
    ):
        scores = await frames.run(cfg, "dev", tmp_path, out, lm, wiki, 4)
    assert scores == frames.replay(out, tmp_path) and scores["passed"] == 1
    assert 2 <= scores["requests"] == len(calls) <= 4
    assert all(call["max_tokens"] == 300 for call in calls)
    assert calls[-1]["chat_template_kwargs"] == {"enable_thinking": False}
    assert "tools" not in calls[-1] and "hidden draft" not in str(calls)
