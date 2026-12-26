"""上线前可复跑的公开问题验收，能检出仅文案答对但资料不符的情况。"""

import pytest


def test_correct_word_requires_source_and_actual_citation():
    from mewcode.web.verify import QUESTIONS, supported

    data = {
        "answer": "Python [S1]",
        "citations": [
            {"id": "S1", "title": "FastAPI", "excerpt": "FastAPI is a web framework."},
            {"id": "S2", "title": "FastAPI", "excerpt": "FastAPI 使用 Python 实现。"},
        ],
    }
    assert not supported(QUESTIONS[0], data)
    data["answer"] = "Python [S2]"
    assert supported(QUESTIONS[0], data)
    data["answer"] = "Python [S8]"
    assert not supported(QUESTIONS[0], data)


@pytest.mark.parametrize(
    "bad",
    [
        "http://outside.example.org",
        "http://user:pass@localhost",
        "http://localhost/?a=3",
        "file:///tmp/path",
    ],
)
def test_probe_rejects_unsafe_endpoint(bad):
    from mewcode.web.verify import endpoint

    with pytest.raises(ValueError):
        endpoint(bad)


@pytest.mark.parametrize("position", [0, 1, 3, 4])
def test_about_sites_uses_unrestricted_queries_and_real_hosts(position, capsys):
    import json

    import httpx

    from mewcode.web.verify import SITES, check

    pending = dict(SITES)

    def receive(request):
        if request.url.path == "/healthz":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/v1/capabilities":
            return httpx.Response(200, json={"sources": ["searxng"]})
        assert request.url.path == "/v1/search"
        body = json.loads(request.content)
        assert "domains" not in body
        (question,) = body["queries"]
        if question == "FastAPI":
            hosts = ["fastapi.tiangolo.com"]
        else:
            domain = pending.pop(question)
            hosts = ["not" + domain, domain + ".bad.example", "other.example"]
            if position:
                hosts.insert(position - 1, "www." + domain)
        return httpx.Response(
            200,
            json={
                "calls": 1,
                "warnings": [],
                "sources": [
                    {"host": host, "title": "FastAPI", "url": f"https://{host}/"}
                    for host in hosts
                ],
            },
        )

    with httpx.Client(
        base_url="https://test.example", transport=httpx.MockTransport(receive)
    ) as client:
        assert check(client, sites=True) == (0 < position <= 3)
    assert not pending
    text = capsys.readouterr().out
    assert "MRR@6" in text and "前三" in text
