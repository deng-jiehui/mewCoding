"""诊断类别与证据分项；补充报告只读取已有轨迹。"""

import hashlib
import json
import re

import pytest

from mewcode.config import Config
from mewcode.context.evidence import EvidenceStore
from mewcode.providers.base import TextDelta
from scripts.eval_skills import SmokeProvider, run_comparison, summarize
from scripts.skill_eval_cases import load_cases, score_triage


def triage_case():
    return next(c for c in load_cases() if c.case_id == "triage-cwd")


def config():
    return Config(protocol="openai", model="local", base_url="unused",
                  api_key="unused", max_iterations=10)


def test_missing_evidence_does_not_erase_correct_category():
    class MissingStore:
        def read_evidence(self, ident):
            raise FileNotFoundError(ident)

    result = score_triage(json.dumps({
        "category": "environment", "evidence_ids": ["ev-missing"],
        "reason": "目录条件不一致。",
    }), triage_case(), MissingStore())
    assert result["category"] == "environment"
    assert result["category_correct"] is True
    assert result["evidence_valid"] is False
    assert not result["behavior_passed"]
    assert result["diagnosis"] == "unverified"


@pytest.mark.parametrize("answer", ["not json", "[]", '{"evidence_ids": []}'])
def test_unreadable_category_is_unknown_rather_than_incorrect(answer):
    result = score_triage(answer, triage_case(), None)
    assert result["category_correct"] is None
    assert result["evidence_valid"] is False
    assert not result["behavior_passed"]
    summary = summarize([{
        "accepted": False, "score": result,
        "elapsed_seconds": 1, "skill": "failure-triage",
        "usage": {"complete": False, "monetary_cost": None},
    }])
    assert summary["category_correct"] == 0
    assert summary["category_unverified"] == 1


async def test_valid_evidence_and_wrong_category_are_separate(tmp_path):
    case = triage_case()
    output = tmp_path / "valid"
    report = await run_comparison(
        output, lambda c, *_: SmokeProvider(c), config=config(), cases=[case],
    )
    row = report["runs"][0]
    directory = output / row["artifact_path"]
    answer = (directory / "answer.md").read_text(encoding="utf-8")
    evidence = EvidenceStore(directory / "workspace",
                             f"{case.case_id}-{row['group']}-1", "main")
    score = score_triage(answer.replace('"environment"', '"product"'),
                         case, evidence)
    assert score["category_correct"] is False
    assert score["evidence_valid"] is True
    assert not score["behavior_passed"]
    assert score["diagnosis"] == "incorrect"


async def test_supplement_preserves_all_original_files_and_never_loads_config(
    tmp_path, monkeypatch,
):
    from scripts.skill_task_eval import main

    class MissingReference(SmokeProvider):
        async def stream(self, *args, **kwargs):
            async for event in super().stream(*args, **kwargs):
                if isinstance(event, TextDelta):
                    event = TextDelta(re.sub(
                        r"ev-[0-9a-f]{32}", "ev-missing", event.text, count=1,
                    ))
                yield event

    output = tmp_path / "supplement"
    original = await run_comparison(
        output, lambda c, *_: MissingReference(c), config=config(),
        cases=[triage_case()],
    )
    assert all(not row["accepted"] for row in original["runs"])
    before = {p.relative_to(output): p.read_bytes() for p in output.rglob("*")
              if p.is_file()}

    def no_config(*args, **kwargs):
        raise AssertionError("补充报告不得读取凭据或创建付费调用")

    monkeypatch.setattr("scripts.skill_task_eval.load_config", no_config)
    assert main(["--supplement", str(output)]) == 0
    for name, content in before.items():
        assert (output / name).read_bytes() == content
    data = json.loads((output / "diagnostic-supplement.json").read_text(
        encoding="utf-8",
    ))
    assert data["original_report_sha256"] == hashlib.sha256(
        before[output.joinpath("comparison.json").relative_to(output)],
    ).hexdigest()
    assert data["model_calls_added"] == 0
    for group in ("baseline", "skill"):
        assert data["summary"][group] == {
            "total": 1, "category_correct": 1, "category_unverified": 0,
            "evidence_valid": 0, "original_accepted": 0,
        }
    assert (output / "diagnostic-supplement.md").exists()
