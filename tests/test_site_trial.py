"""真实网站检索的离线复判只用预先固定的域名和后端实际保留的来源。"""

import json

import httpx
import pytest


async def test_site_protocol_blinds_targets_and_verifies_group_matches():
    from mewcode.evaluation.horizon import sites

    calls = []
    targets = dict(sites.CASES)

    def handle(req):
        assert req.url.path == "/v1/search"
        prompt = json.loads(req.content)
        questions = prompt.pop("queries")
        calls.append(len(questions))
        assert prompt == {"limit": 6}
        assert all(q in targets and targets[q] not in q for q in questions)
        sources = [
            {
                "host": targets[q],
                "url": f"https://{targets[q]}/?key=excluded",
                "matched": [i],
                "excerpt": "do not archive this",
            }
            for i, q in enumerate(questions, 1)
        ]
        return httpx.Response(
            200, json={"sources": sources, "calls": len(questions), "warnings": []}
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handle), base_url="http://local.test"
    ) as client:
        record = await sites.run(client)
    assert calls == [1] * 12 + [3] * 4
    assert record["singles"]["first"] == 12
    assert record["groups"]["complete"] == 4
    assert record["groups"]["top3"] == 12
    assert record["groups"]["mrr"] == pytest.approx(0.6111, abs=0.0001)
    assert record["calls"] == 24
    assert sites.regrade(record) == record
    assert "excluded" not in json.dumps(record) and "archive this" not in json.dumps(
        record
    )
    record["rows"][-1]["sources"][0]["matched"] = [2]
    with pytest.raises(ValueError):
        sites.regrade(record)
    changed = sites.score(record["rows"])
    assert changed["groups"]["complete"] == 3
    assert changed["groups"]["top3"] == 11


@pytest.mark.parametrize(
    "malformed", ["missing", "budget", "invalid", "duplicates", "order"]
)
def test_invalid_records_never_count_as_success(malformed):
    from mewcode.evaluation.horizon import sites

    rows = [
        {"indices": group, "sources": [], "calls": 1, "warnings": 0}
        for group in sites.plan()
    ]
    if malformed == "budget":
        rows[0]["calls"] = 13
    elif malformed == "missing":
        rows.pop()
    elif malformed == "order":
        rows[:2] = reversed(rows[:2])
    elif malformed == "duplicates":
        rows[0]["sources"] = [{"host": "example.org", "matched": [1, 1]}]
    else:
        rows[0]["sources"] = [{"host": "example.org", "matched": [0]}]
    with pytest.raises(ValueError):
        sites.score(rows)


async def test_site_trial_refuses_inconsistent_hosts():
    from mewcode.evaluation.horizon import sites

    def handle(req):
        return httpx.Response(
            200,
            json={
                "sources": [
                    {
                        "url": "https://elsewhere.org/",
                        "host": sites.CASES[0][1],
                        "matched": [1],
                    }
                ],
                "calls": 1,
                "warnings": [],
            },
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handle), base_url="http://local.test"
    ) as client:
        with pytest.raises(ValueError):
            await sites.run(client)


async def test_second_set_is_disjoint_and_not_interchangeable():
    from mewcode.evaluation.horizon import sites

    first = set(dict(sites.CASES).values())
    sent = set()

    def collect(req):
        payload = json.loads(req.content)
        sent.update(payload["queries"])
        return httpx.Response(
            200, json={"sources": [], "calls": 1, "warnings": ["partial"]}
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(collect), base_url="http://test"
    ) as client:
        record = await sites.run(client, split="holdout")
    assert sent == set(dict(sites.RESERVE)) and not sent.intersection(dict(sites.CASES))
    assert len(sites.RESERVE) == 12
    assert not first.intersection(dict(sites.RESERVE).values())
    assert record["warnings"] == len(sites.plan())
    assert sites.regrade(record)["singles"]["top6"] == 0
    record["schema"] = "general-sites-1"
    with pytest.raises(ValueError):
        sites.regrade(record)


def test_study_regrades_only_matched_site_responses(tmp_path):
    import hashlib
    from copy import deepcopy

    from mewcode.evaluation.horizon import overview, sites, study

    rows = [
        {"indices": group, "sources": [], "calls": len(group), "warnings": 1}
        for group in sites.plan()
    ]
    pairs = [[f"{i:064x}", "b" * 64] for i in range(12)] * 2
    before = {
        "name": "before",
        "runtime": "a" * 64,
        "commit": "1234567",
        "pairs": pairs,
        "response_pairs_sha256": hashlib.sha256(json.dumps(pairs).encode()).hexdigest(),
        "score": sites.score(rows),
    }
    rows = deepcopy(rows)
    rows[0]["sources"] = [{"host": sites.CASES[0][1], "matched": [1]}]
    after = {**before, "name": "after", "score": sites.score(rows)}
    bundle = {"schema": "sites-study-1", "comparisons": [before, after]}
    trial = {
        "kind": "sites",
        "archive": "sites.json",
        "label": "站点复核",
        "left": "before",
        "right": "after",
    }
    (tmp_path / "study.json").write_text(
        json.dumps({"schema": 1, "trials": [trial]}), encoding="utf8"
    )
    (tmp_path / "sites.json").write_text(json.dumps(bundle), encoding="utf8")
    assert study.build(tmp_path, tmp_path / "report")
    page = (tmp_path / "report/report.html").read_text("utf8")
    evidence = json.loads((tmp_path / "report/verification.json").read_text("utf8"))
    _, summary = overview.index(evidence["trials"])
    assert "0/12 → 1/12" in summary and "目标站点" in summary
    assert "16/16" in page and "MRR@6" in page
    for field, replacement in [
        ("name", "before"),
        ("runtime", "short"),
        ("score", sites.score(rows, split="holdout")),
        ("response_pairs_sha256", "d" * 64),
    ]:
        broken = deepcopy(bundle)
        broken["comparisons"][1][field] = replacement
        with pytest.raises(ValueError):
            sites.compare(broken, "before", "after")
    altered = [[req, "c" * 64] for req, _ in pairs]
    after["pairs"] = altered
    after["response_pairs_sha256"] = hashlib.sha256(
        json.dumps(altered).encode()
    ).hexdigest()
    with pytest.raises(ValueError, match="响应"):
        sites.compare(bundle, "before", "after")
