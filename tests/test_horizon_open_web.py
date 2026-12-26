"""公开单问只发送自然问句，必须把本轮真实官网证据和同句答案对应起来。"""

import json

import httpx
import pytest

from mewcode.evaluation.horizon.open_web import CASES, assess, probe


def payload():
    fact = {
        "id": "S1",
        "host": "www.sqlite.org",
        "url": "https://www.sqlite.org/news",
        "title": "Release announcement",
        "excerpt": "Window functions were added in SQLite 3.25.0. private-trace",
    }
    return {
        "model_evidence": [fact],
        "citations": [fact.copy()],
        "answer": "SQLite added window functions in 3.25.0 [S1].",
        "search_calls": 2,
        "model_calls": 1,
        "searched_at": "2026-10-01T00:00:00Z",
        "search_status": "evidence",
    }


@pytest.mark.parametrize(
    "case,example",
    [
        (0, "SQLite added window functions in 3.25.0."),
        (1, "The Universal Postal Union was established in 1874."),
        (2, "Ground to tip of torch 305'1\"."),
        (3, "Go 1.18 introduced generics."),
        (4, "清政府于1909年批准筹建京师图书馆。"),
        (5, "香港中文大學於1963年正式成立。"),
        (6, "港珠澳大橋全長55公里。"),
        (7, "中山大学由孙中山先生在1924年创办。"),
    ],
)
def test_website_must_reach_model_and_support_a_cited_value(case, example):
    data = payload()
    data["answer"] = example[:-1] + " [S1]。"
    item = data["model_evidence"][0]
    item.update(
        url=f"https://{CASES[case].host}/intro",
        host=CASES[case].host,
        excerpt=example,
    )
    data["citations"] = [item.copy()]
    result = assess(CASES[case], data)
    assert result["passed"] and result["input_fact"] and result["evidence_hit"]


@pytest.mark.parametrize(
    "change",
    [
        {"answer": "It was 3.25.0. Read the release notes [S1]."},
        {"answer": "It was 3.25.0 [S2]."},
        {"answer": "Not 3.25.0 [S1]."},
        {"answer": "无法确定是否为 3.25.0 [S1]。"},
        {"answer": "3.25.01 [S1]."},
        {"answer": "13.25.0 [S1]."},
        {"search_calls": 0},
        {"model_calls": 0},
        {"searched_at": None},
        {"search_status": "unavailable"},
        {"model_evidence": []},
        {"citations": []},
    ],
)
def test_a_number_alone_or_missing_receipt_is_not_enough(change):
    assert not assess(CASES[0], {**payload(), **change})["passed"]


@pytest.mark.parametrize(
    "change",
    [
        {"host": "sqlite.org.fake"},
        {"url": "https://sqlite.org@someone.example/"},
        {"url": "https://sqlite.org.fake/"},
        {"excerpt": "Window functions are documented here."},
        {"excerpt": "The last API update was 3.25.0."},
        {"excerpt": "Changed support for window functions in 3.25.01."},
    ],
)
def test_publisher_and_feature_are_checked(change):
    data = payload()
    for item in data["citations"] + data["model_evidence"]:
        item.update(change)
    row = assess(CASES[0], data)
    assert not row["passed"] and not row["input_fact"]


def test_citation_cannot_silently_replace_the_excerpt_afterwards():
    data = payload()
    data["citations"][0]["excerpt"] += " Different source."
    row = assess(CASES[0], data)
    assert row["input_fact"] and not row["passed"]


def test_one_independent_temporary_request_per_case():
    requests = []

    def handle(req):
        value = json.loads(req.content)
        assert req.url.path == "/v1/chat"
        assert req.url.params["include_model_evidence"] == "true"
        assert value == {
            "message": CASES[len(requests)].prompt,
            "temporary": True,
            "search": "required",
            "search_options": {"depth": "deep", "limit": 6},
        }
        requests.append(req)
        if len(requests) == 2:
            return httpx.Response(503, text="private-trace")
        result = payload()
        if len(requests) == 3:
            result["search_calls"] = 13
        if len(requests) == 4:
            result["model_evidence"] = None
        return httpx.Response(200, json=result)

    with httpx.Client(
        base_url="https://test", transport=httpx.MockTransport(handle)
    ) as c:
        summary = probe(c)
    assert summary["passed"] == 1 and summary["total"] == len(requests) == 8
    assert summary["unknown_calls"] == 3 and summary["upstream"] == 10
    assert summary["rows"][1]["error"] == "503"
    assert "private-trace" not in json.dumps(summary)
    assert len({case.host for case in CASES}) == len(CASES)
