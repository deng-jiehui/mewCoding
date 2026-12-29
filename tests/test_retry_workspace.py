import hashlib
import json

import pytest

from scripts.audit_retries import audit_arm, clean_fix
from scripts.retry_workspace import DIAGNOSTICS, PROCEDURE, diagnose, failures, retry_case
from scripts.train_retry_pair import pair


def action(path, value):
    return dict(text=(
        "<tool_call>\n<function=edit_file>\n"
        f"<parameter=path>\n{path}\n</parameter>\n"
        "<parameter=old_string>\nx + 1\n</parameter>\n"
        f"<parameter=new_string>\nx + {value}\n</parameter>\n</function>\n</tool_call>"
    ), status="applied", outputs=50, inputs=300, truncated=False)


def trajectory(key, value, expected):
    done = dict(text="DONE", status="done", outputs=2, inputs=400, truncated=False)
    return dict(id=key, passed=value == expected,
                turns=[action("a.py", value), done],
                probe_error=None if value == expected else "behavior")


@pytest.fixture
def experiment(tmp_path, monkeypatch):
    monkeypatch.setattr("scripts.audit_retries.SEEDS", (1, 2))
    train = tmp_path / "train.jsonl"
    cases, rows, probes = [], [], {}
    for target in (2, 3, 4):
        key = str(target)
        code = "def f(x):\n    return x + 1\n"
        def check(delta, x):
            return dict(name="f", tests=[[x, x + delta]])

        cases.append(dict(split="train", id=key, issue=f"issue {key}",
                          files={"a.py": code, "b.py": code},
                          checks={"a.py": check(target, 0), "b.py": check(1, 0)}))
        rows.append(trajectory(key, 2, target))
        if target != 2:
            probes[key] = dict(goal={"a.py": check(target, 5)}, keep={"b.py": check(1, 5)})
    train.write_text("".join(json.dumps(c) + "\n" for c in cases))
    digest = hashlib.sha256(train.read_bytes()).hexdigest()
    source = dict(split="train", arm="M0H0", sha256=digest, rows=rows)
    for seed in (1, 2):
        for arm in ("plain", "feedback"):
            retry = [trajectory("3", 3, 3), trajectory("4", 4 if arm == "feedback" else 2, 4)]
            report = dict(train_sha256=digest, arm=arm, model="M0", seed=seed, rows=retry)
            (tmp_path / f"M0-{seed}-{arm}.json").write_text(json.dumps(report))
    return train, source, dict(train_sha256=digest, cases=probes)


def test_feedback_is_categorical_and_not_an_answer(experiment):
    case, error = failures(*experiment)[0]
    assert retry_case(case, error, "plain") == case
    assert retry_case(case, error, "feedback")["issue"] == case["issue"] + "\n" + DIAGNOSTICS[error]
    assert retry_case(case, error, "guided")["issue"].endswith(PROCEDURE)
    probe = experiment[2]["cases"][case["id"]]
    assert diagnose(case["files"], probe) == "behavior"
    assert diagnose(dict.fromkeys(case["files"], "def f(x):\n    return x + 3\n"), probe) == "regression"
    assert diagnose(dict.fromkeys(case["files"], "bad"), probe) == "both"


def test_strict_training_inputs(experiment):
    train, source, probes = experiment
    for bad in (dict(source, split="dev"), dict(source, sha256="stale"), dict(source, arm="M1H0")):
        with pytest.raises(ValueError):
            failures(train, bad, probes)
    probes["cases"]["3"]["goal"]["a.py"]["tests"] = [[0, 3]]
    with pytest.raises(ValueError, match="separate"):
        failures(train, source, probes)


def test_matched_replay_and_guidance_removal(experiment, tmp_path):
    result = pair(*experiment, tmp_path)
    a, b = result["control"], result["replacement"]
    assert len(a) == len(b) == 2 and a[:-1] == b[:-1]
    assert a[-1][0]["id"] == "3" and b[-1][0]["id"] == "4"
    assert b[-1][0]["issue"] == "issue 4"
    chosen = failures(*experiment)
    summary, fixes = audit_arm(chosen, experiment[2], tmp_path, "M0", "feedback")
    assert summary["counts"]["passed"] == 4 and len(fixes) == 2
    assert set(fixes["4"]) == {"id", "issue", "output"}


def test_no_truncated_or_false_success(experiment, tmp_path):
    case, _ = failures(*experiment)[0]
    probe = experiment[2]["cases"][case["id"]]
    assert clean_fix(case, [dict(action("a.py", 3), truncated=True)], probe) is None
    assert clean_fix(case, [action("a.py", 9)], probe) is None
    path = tmp_path / "M0-1-plain.json"
    report = json.loads(path.read_text())
    report["rows"][1]["passed"] = True
    path.write_text(json.dumps(report))
    with pytest.raises(ValueError, match="outcome"):
        pair(*experiment, tmp_path)
