"""长报告的索引区分交付、修复和检索覆盖，不累加重复批次。"""

import pytest


def record(kind, result, label="结论", equal=True):
    return {
        "trial": {"kind": kind, "label": label},
        "result": result,
        "identical": equal,
    }


def frames(title):
    return record(
        "frames",
        {
            "passed": 1,
            "total": 4,
            "exact": 2,
            "retrieved": 6,
            "cited": 4,
            "references": 8,
            "requests": 11,
        },
        title,
    )


def pair():
    data = {
        "accepted": 2,
        "projects": 5,
        "delivered": 10,
        "stages": 15,
        "hidden": 51,
        "hidden_total": 80,
        "requests": 120,
    }
    return record(
        "coding", {"before": data, "after": {**data, "hidden": 69, "requests": 110}}
    )


def test_interleaved_types_point_to_the_correct_panels_and_disclose_replay_drift():
    from mewcode.evaluation.horizon.overview import index

    data = {
        "fixed": 2,
        "fail_to_pass": 7,
        "preserved": 1,
        "pass_to_pass": 4,
        "cases": [{}],
        "resolved": 0,
        "accepted": 0,
        "requests": 5,
    }
    entries = [
        frames("<script>"),
        pair(),
        record("verified", {"before": data, "after": data}, "真实修复", False),
        pair(),
        frames("双跳"),
    ]
    links, body = index(entries)
    assert links.count("href=") == 3
    assert body.count('href="#result-') == 2 and body.count('href="#table-') == 3
    assert "<script>" not in body and "&lt;script&gt;" in body
    assert '#table-2">真实修复</a>' in body and "首判有差异" in body
    assert "51/80 → 69/80" in body and "120 → 110" in body
    assert "2/7 → 2/7" in body and "1/4 → 1/4" in body
    assert "短答案" in body and "6/8" in body and "4/8" in body
    assert "不相加" in body


def test_web_facts_and_learning_have_separate_denominators():
    from mewcode.evaluation.horizon.overview import index

    group = {
        "delivered": 6,
        "implicit_delivered": 1,
        "implicit_total": 3,
        "formats": 5,
        "formats_total": 6,
        "requests": 42,
    }
    learning = {
        "off": {"scores": group},
        "on": {"scores": {**group, "implicit_delivered": 3}},
    }
    web = {
        "complete": 1,
        "dialogs": 2,
        "passed": 7,
        "turns": 8,
        "followups": 5,
        "unanswered_correct": 2,
        "requests": 20,
    }
    diagnostic = {
        "task": {
            "base": {"passed": 0, "total": 1},
            "reference": {"passed": 1, "total": 1},
            "batches": {"same": {"passed": 1, "total": 1}},
        }
    }
    _, content = index(
        [
            record("continuity", learning),
            record("research", web),
            record("examples", diagnostic),
        ]
    )
    assert "1/3 → 3/3" in content and "5/6 → 5/6" in content
    assert "7/8" in content and "5/6" in content and "2/2" in content
    assert "仅诊断" in content and "#table-3" in content


def test_unpaired_runs_do_not_become_zero_accuracy():
    from mewcode.evaluation.horizon.overview import index

    item = pair()
    for side in item["result"].values():
        side.update(
            projects=0, stages=0, hidden_total=0, accepted=0, delivered=0, hidden=0
        )
    _, body = index([item])
    assert "0/0" not in body and "未配对" in body
    with pytest.raises(ValueError):
        index([record("untrusted html", {})])
