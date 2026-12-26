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


@pytest.mark.parametrize("mode", ["hit", "wrong", "mixed", "external"])
def test_probe_requires_the_fact_in_the_expected_article(capsys, mode):
    import json

    import httpx

    from mewcode.web.verify import PASSAGES, check

    seen = []
    facts = (
        "August 10, 1969",
        "Titan IIIE",
        "every 7 years",
        "85 feet",
        "John Hunt",
        "8,850",
        "1925",
        "632",
    )

    def receive(request):
        if request.url.path == "/healthz":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/v1/capabilities":
            return httpx.Response(200, json={"sources": ["wikipedia"]})
        assert request.url.path == "/v1/search"
        body = json.loads(request.content)
        (q,) = body["queries"]
        if q == "FastAPI":
            items = [{"host": "github.com", "title": q}]
        else:
            index = len(seen)
            assert body["domains"] == ["wikipedia.org"] and body["depth"] == "deep"
            assert q == PASSAGES[index][0] and facts[index] not in q
            seen.append(q)
            title = PASSAGES[index][1][0]
            host = "en.wikipedia.org"
            url = f"https://{host}/wiki/{title.replace(' ', '_')}"
            if mode == "external":
                url = url.replace(host, host + ".example")
            if mode == "wrong":
                url += "_list"
            page = {"host": host, "url": url, "title": title}
            items = [
                {**page, "excerpt": "Missing" if mode == "mixed" else facts[index]},
                {
                    **page,
                    "url": url + "_other",
                    "title": "Other",
                    "excerpt": facts[index],
                },
            ]
        return httpx.Response(200, json={"calls": 3, "warnings": [], "sources": items})

    with httpx.Client(
        base_url="https://test.example", transport=httpx.MockTransport(receive)
    ) as client:
        assert check(client, passages=True) == (mode == "hit")
    assert len(seen) == 8
    assert f"事实命中 {8 if mode == 'hit' else 0}/8" in capsys.readouterr().out
