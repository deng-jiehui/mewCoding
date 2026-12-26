"""跨会话评测不能依赖用户自己的偏好或模型，也不能接受混批或改分。"""

import json

import pytest


async def test_replay_has_independent_histories_and_real_persistence(
    tmp_path, monkeypatch
):
    from mewcode.evaluation.horizon import retention

    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    first = await retention.measure()
    second = await retention.measure()
    assert first == second
    assert first["events"] >= 100
    assert first["total"] >= 30
    assert len(first["groups"]) >= 4
    assert {c["id"] for c in first["results"]} == set(retention.expectations())
    assert first["passed"] == sum(row["passed"] for row in first["results"])
    assert not list(tmp_path.iterdir())
    assert "retention-private-example" not in json.dumps(first)
    assert "INSERT INTO" not in json.dumps(first)
    assert retention.regrade(first) == first


@pytest.mark.parametrize("key", ["results", "suite", "events", "passed", "runtime"])
def test_regrade_rejects_tampered_data(key):
    from mewcode.evaluation.horizon import retention

    record = retention.score("0" * 64, retention.expectations())
    if key == "results":
        record[key][1] = record[key][0]
    elif isinstance(record[key], str):
        record[key] = "wrong"
    else:
        record[key] += 1
    with pytest.raises(ValueError):
        retention.regrade(record)


def test_grade_exact_including_unexpected_injections():
    from mewcode.evaluation.horizon import retention

    probes = retention.expectations()
    ideal = retention.score("0" * 64, probes)
    assert ideal["passed"] == ideal["total"]
    first = next(iter(probes))
    changed = retention.score("0" * 64, {**probes, first: ["unexpected"]})
    assert changed["passed"] == ideal["passed"] - 1
    assert changed["results"][0]["expected"] == probes[first]
    with pytest.raises(ValueError):
        retention.score("0" * 64, {})


def test_study_handles_a_retention_series_without_a_model_or_docker(tmp_path):
    from mewcode.evaluation.horizon import retention, study

    specs = []
    for i in range(5):
        entry = tmp_path / str(i)
        entry.mkdir()
        spec = {"kind": "retention", "archive": entry.name, "label": f"记录 {i}"}
        specs.append(spec)
        probes = retention.expectations()
        probes[next(iter(probes))] = ["<未确认>"]
        record = retention.score(str(i) * 64, probes)
        (entry / "results.json").write_text(json.dumps(record), "utf8")
    manifest = {"schema": 1, "trials": specs}
    (tmp_path / "study.json").write_text(json.dumps(manifest), "utf8")
    target = tmp_path / "report"
    assert study.build(tmp_path, target)
    html = (target / "report.html").read_text("utf8")
    assert "跨会话状态" in html and "不调用模型" in html
    assert "50/51" in html and "技能验证和复核" in html
    assert "<未确认>" not in html and "首次组合" in html
    record["results"].pop()
    (entry / "results.json").write_text(json.dumps(record), "utf8")
    with pytest.raises(ValueError):
        study.build(tmp_path, tmp_path / "invalid")
