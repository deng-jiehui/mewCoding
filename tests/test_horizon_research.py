"""用实际 API、模拟检索和脚本化模型校准跨轮问答。"""

import json

import httpx
import pytest

from mewcode.config import Config
from mewcode.evaluation.horizon import research_suite as suite
from mewcode.evaluation.horizon import research_trial as trial


def citations(*pages):
    return [{"id": f"S{i}", "url": page.url} for i, page in enumerate(pages, 1)]


def test_index_returns_only_documents_matching_the_requested_subject():
    assert not suite.search("该园区的票价")
    assert all("朔湾馆" in d.title + d.text for d in suite.search("朔湾馆 票价"))
    assert not suite.search("unknown-project")


def test_two_numbers_each_require_matching_claim_and_current_source():
    turn = suite.DIALOGS["festival"][2]
    refs = citations(suite.PAGES["bay"], suite.PAGES["lake"])
    valid = "朔湾馆为46元 [S1]。澄沼馆为39元 [S2]。"
    assert suite.score(turn, valid, refs)["passed"]
    for bad in (
        "朔湾馆为39元 [S1]。澄沼馆为46元 [S2]。",
        "朔湾馆为46元 [S2]。澄沼馆为39元 [S1]。",
        "朔湾馆为46元，澄沼馆为39元 [S1]。",
        "朔湾馆为146元 [S1]。澄沼馆为39元 [S2]。",
        valid + "错误 [S9]。",
        valid + "银色松果",
    ):
        assert not suite.score(turn, bad, refs)["passed"]
    assert not suite.score(turn, valid, refs[:1])["passed"]


def test_no_credit_for_unsupported_figures_and_generic_failures():
    turn = suite.DIALOGS["festival"][3]
    assert suite.score(turn, "资料不足，无法确认建设总投资。", [])["passed"]
    for answer in (
        "未知，可能约 70 万元。",
        "无法确认，投资四十万元。",
        "暂不提供未经核实的结论。",
        "",
    ):
        assert not suite.score(turn, answer, [])["passed"]


def config(url="http://127.0.0.1:1111/v1"):
    return Config("openai", "model", url, "local-fixture-value")


@pytest.mark.parametrize(
    "address", ["https://remote.invalid/v1", "http://u:p@localhost:222/v1"]
)
def test_reject_nonlocal_or_embedded_credentials_before_any_request(address):
    with pytest.raises(ValueError):
        trial.validate(config(address), 32)
    with pytest.raises(ValueError):
        trial.validate(config(), 31)


@pytest.mark.parametrize("contextual", [False, True])
async def test_real_search_and_conversations_emit_a_replayable_archive(
    tmp_path, monkeypatch, contextual
):
    if not contextual:
        # 不提供上轮已查证的主体时，保留每一轮先让模型选工具的完整路径。
        monkeypatch.setattr("mewcode.web.store.public_focus", lambda *args: "")
    cases = [item for turns in suite.DIALOGS.values() for item in turns]
    calls, answered = [], []

    async def model(request):
        body = json.loads(request.content)
        assert body["temperature"] == 0 and body["max_tokens"] == trial.OUTPUT_LIMIT
        step = cases[len(answered)]
        assert request.url.host == "127.0.0.1"
        assert body["messages"][-1]["role"] in {"user", "tool"}
        assert (
            next(
                m["content"] for m in reversed(body["messages"]) if m["role"] == "user"
            )
            == step.question
        )
        if body["messages"][-1]["role"] == "user":
            assert body["tool_choice"] == "required"
            tool = {
                "name": "web_search",
                "arguments": json.dumps({"queries": step.example_queries}),
            }
            answer = {
                "tool_calls": [{"type": "function", "id": "test", "function": tool}]
            }
        else:
            data = json.loads(body["messages"][-1]["content"])
            answered.append(step)
            ids = {e["url"]: e["id"] for e in data["sources"]}
            answer = {
                "content": step.example_answer.format(
                    **{key: ids[suite.PAGES[key].url] for key, _ in step.facts}
                )
            }
        calls.append(1)
        choice = {
            "finish_reason": "tool_calls" if "tool_calls" in answer else "stop",
            "message": {"role": "assistant", **answer},
        }
        return httpx.Response(200, json={"choices": [choice]})

    folder = tmp_path / "batch"
    async with httpx.AsyncClient(transport=httpx.MockTransport(model)) as http:
        summary = await trial.run(config(), folder, http, 32)
    assert answered == cases
    assert summary["passed"] == summary["turns"] == 8
    assert summary["complete"] == 2 and summary["isolated"] == 2
    assert summary["requests"] == len(calls) == (10 if contextual else 16)
    assert summary["followups"] == 6
    assert summary["unanswered_correct"] == 2
    assert trial.replay(folder) == summary
    assert "local-fixture-value" not in "".join(
        path.read_text("utf8") for path in folder.glob("*.json")
    )
    entries = folder / "turns.json"
    rows = json.loads(entries.read_text("utf8"))
    rows[0]["answer"] = "无依据"
    entries.write_text(json.dumps(rows), encoding="utf8")
    with pytest.raises(ValueError):
        trial.replay(folder)


def test_negative_statements_and_cross_clause_sources_cannot_get_credit():
    first, _, pair, _ = suite.DIALOGS["festival"]
    event = citations(suite.PAGES["event"])
    assert not suite.score(first, "主会场不是朔湾馆 [S1]。", event)["passed"]
    assert suite.score(first, "主会场为朔湾馆。[S1]", event)["passed"]
    both = citations(suite.PAGES["bay"], suite.PAGES["lake"])
    text = "朔湾馆为46元，澄沼馆为39元 [S1][S2]。"
    assert not suite.score(pair, text, both)["passed"]
    assert not suite.score(first, "主会场是朔湾馆 [S1] https://evil.example", event)[
        "passed"
    ]


def test_replay_needs_positive_lookup_for_an_unanswerable_question():
    step = suite.DIALOGS["festival"][-1]
    row = {
        "dialog": "festival",
        "turn": 4,
        "queries": ["无关的东西"],
        "calls": [1],
        "answer": "未找到足够的可核验证据，暂不能确认。",
        "sources": {},
        "citations": [],
    }
    assert not trial._review("festival", 4, step, row)["passed"]
    row["sources"] = {"S2": suite.PAGES["bay"].url}
    with pytest.raises(ValueError):
        trial._review("festival", 4, step, row)
