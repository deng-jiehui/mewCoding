"""连续联网检索的验收独立核对当前轮引证和时序。"""

import json
from uuid import uuid4

import httpx
import pytest

from mewcode.evaluation.horizon.web_history import STORIES, assess, probe


def response(answer, ident):
    return {
        "answer": answer,
        "citations": [
            {
                "id": "S1",
                "host": "home.cern",
                "url": "https://home.cern/story",
                "title": "Web History",
                "excerpt": "The World Wide Web was invented in 1989 at CERN.",
            },
            {
                "id": "S2",
                "host": "www.w3.org",
                "url": "https://www.w3.org/about",
                "title": "W3C",
                "excerpt": "The W3C was founded in 1994.",
            },
        ],
        "conversation_id": ident,
        "search_calls": 2,
        "model_calls": 1,
        "search_status": "evidence",
        "searched_at": "2026-01-02T12:00:00Z",
    }


FIRST = "The World Wide Web was invented in 1989 [S1]."
SECOND = "W3C was founded in 1994 [S2]."


@pytest.mark.parametrize(
    ("answer", "ok"),
    [
        (FIRST + "\n" + SECOND, True),
        (SECOND + " " + FIRST, False),
        (FIRST + SECOND.replace("1994", "1989"), False),
        (FIRST + SECOND.replace("S2", "S1"), False),
        (FIRST.replace("was", "was not") + SECOND, False),
        (FIRST + " 1994 [S2].", False),
        ("1989 [S1].\n" + SECOND, False),
        (FIRST + SECOND + " [S5]", False),
    ],
)
def test_check_each_claim_in_chronological_order(answer, ok):
    assert assess(STORIES[0].facts, response(answer, str(uuid4())))["passed"] is ok


@pytest.mark.parametrize("fault", ["host", "url", "year", "relation", "calls", "time"])
def test_wrong_source_cannot_confirm_an_event(fault):
    data = response(FIRST + SECOND, str(uuid4()))
    doc = data["citations"][1]
    if fault == "host":
        doc["host"] = "www.w3.org.fake.org"
    elif fault == "url":
        doc["url"] = "https://fake.org/?site=w3.org"
    elif fault == "year":
        doc["excerpt"] = "The W3C was founded in 1995."
    elif fault == "relation":
        doc["excerpt"] = "An office closed in 1994."
    elif fault == "time":
        data["searched_at"] = None
    else:
        data["search_calls"] = 0
    assert not assess(STORIES[0].facts, data)["passed"]


def test_probe_reuses_only_one_session_per_topic_and_does_not_send_labels():
    calls = []
    ids = [str(uuid4()) for _ in STORIES]

    def serve(req):
        assert req.url.path == "/v1/chat"
        data = json.loads(req.content)
        story, turn = divmod(len(calls), 3)
        assert data.get("conversation_id") == (ids[story] if turn else None)
        assert data["search"] == "required" and not data.get("temporary")
        assert data["search_options"]["depth"] == "deep"
        for fact in STORIES[story].facts:
            assert str(fact.year) not in str(data) and "https://" not in str(data)
        calls.append(data)
        if story == 0:
            answer = (FIRST, SECOND, FIRST + SECOND)[turn]
        else:
            answer = "UNTRUSTED_PRIVATE_TEXT"
        return httpx.Response(200, json=response(answer, ids[story]))

    with httpx.Client(
        transport=httpx.MockTransport(serve), base_url="http://test"
    ) as c:
        report = probe(c)
    assert report["total"] == len(calls) == 9 and report["passed"] == 3
    assert report["stories_passed"] == 1
    assert report["upstream"] == 18 and report["model_calls"] == 9
    assert not any(s in str(report) for s in ids + ["UNTRUSTED_PRIVATE_TEXT", FIRST])


def test_interrupted_story_keeps_its_denominator_and_never_sends_the_next_turn():
    with httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(502)),
        base_url="http://test",
    ) as c:
        report = probe(c)
    assert report["total"] == 9 and report["passed"] == 0
    assert report["unknown_calls"] == 3 and report["skipped"] == 6


def test_comparison_rejects_contradictory_extra_years_and_empty_search_state():
    facts = STORIES[0].facts
    data = response(FIRST + SECOND + " W3C was founded in 1997 [S2].", str(uuid4()))
    assert not assess(facts, data)["passed"]
    data = response(FIRST + SECOND, str(uuid4()))
    data["search_status"] = "empty"
    assert not assess(facts, data)["passed"]


def test_reused_session_invalidates_only_the_affected_thread():
    ident = str(uuid4())

    def serve(req):
        return httpx.Response(200, json=response(FIRST + SECOND, ident))

    with httpx.Client(
        transport=httpx.MockTransport(serve), base_url="http://test"
    ) as c:
        report = probe(c)
    assert report["skipped"] == 4
    for i in (3, 6):
        assert report["rows"][i]["error"] == "invalid_response"


def test_boundaries_require_supported_launch_and_museum_dates():
    data = response("哈勃于1990年发射 [S1]。韦伯于2021年升空 [S2]。", str(uuid4()))
    for doc, host, claim in zip(
        data["citations"],
        ["science.nasa.gov", "www.esa.int"],
        ["Hubble launched in 1990.", "Webb launch date 25 December 2021."],
        strict=True,
    ):
        doc.update(host=host, url=f"https://{host}/path", title="Space", excerpt=claim)
    assert assess(STORIES[1].facts, data)["passed"]
    data["answer"] = (
        "国立历史博物馆筹备处于1912年成立 [S1]。上海博物馆创建于1952年 [S2]。"
    )
    for doc, host, claim in zip(
        data["citations"],
        ["www.chnmuseum.cn", "shanghaimuseum.net"],
        ["国立历史博物馆筹备处成立于1912年。", "上海博物馆创建于1952年。"],
        strict=True,
    ):
        doc.update(host=host, url=f"https://{host}/path", title="沿革", excerpt=claim)
    assert assess(STORIES[2].facts, data)["passed"]
