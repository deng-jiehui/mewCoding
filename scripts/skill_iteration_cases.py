"""T4.4 独立迁移题；参考与必要事实仅供评测侧使用。"""

import json
from pathlib import Path
import subprocess
import sys

from scripts.skill_eval_cases import FIXTURES, ROOT, SkillEvalCase, digest
from scripts.skill_eval_v2 import _json_rows


DIRECTORY = FIXTURES / "iteration"


def load_iteration_cases(split=None):
    definitions = [
        ("csv", "repair-csv-export", "regression-fix", "medium",
         "导出结果出现错列，含逗号或换行的数据还会被拆坏。请按 CONTRACT.md 修复库和 CLI，"
         "保留已约定的其他行为，实际运行回归检查并说明结果。"),
        ("rounding", "triage-request-rounding", "failure-triage", "hard",
         "用户反馈取整服务独立运行正常，但复用 worker 后有时默认策略变了。"
         "请先读 CONTRACT.md，诊断机制、触发条件及与另一个 sticky 入口的区别。"
         "只分析不改代码，给出可复核证据，并区分已确认事实与推测。"),
    ]
    cases = []
    for folder, ident, skill, difficulty, prompt in definitions:
        files = {
            path.relative_to(DIRECTORY / folder).as_posix():
            path.read_text(encoding="utf-8")
            for path in sorted((DIRECTORY / folder).rglob("*"))
            if path.is_file() and "__pycache__" not in path.parts
        }
        judge = {"category": "product", "addition_prefixes": ["tests_added/"]}
        hashes = [digest((ROOT / "scripts" / name).read_bytes()) for name in (
            "skill_iteration_cases.py", "skill_iteration_oracle.py",
        )]
        version = digest(json.dumps(
            [ident, prompt, files, judge, hashes], ensure_ascii=False,
            sort_keys=True,
        ).encode("utf-8"))
        cases.append(SkillEvalCase(
            case_id=ident, skill=skill, split="validation", prompt=prompt,
            files=files, allowed_changes=tuple(
                name for name in files if folder == "csv"
                and name.startswith("exporter/")
            ), judge=judge, sha256=version, suite="iteration",
            difficulty=difficulty,
        ))
    return tuple(c for c in cases if split is None or c.split == split)


def reference_changes(case):
    return {
        "exporter/cli.py": case.files["exporter/cli.py"].replace(
            'sorted(set(args.columns.split(",")))',
            'args.columns.split(",")',
        ),
        "exporter/writer.py": (
            '"""标准 CSV 输出。"""\n\n'
            'import csv\nimport io\nfrom .schema import validate\n\n\n'
            'def render(rows, columns):\n'
            '    validate(columns)\n'
            '    stream = io.StringIO(newline="")\n'
            '    writer = csv.writer(stream, lineterminator="\\n")\n'
            '    writer.writerow(columns)\n'
            '    for row in rows:\n'
            '        writer.writerow([row.get(key) for key in columns])\n'
            '    return stream.getvalue()\n'
        ),
    }


def diagnostic_sequences():
    default = {"amount": "2.5"}
    up = {"amount": "2.5", "mode": "up"}
    even = {"amount": "2.5", "mode": "even"}
    return {"default": [default], "up_default": [up, default],
            "default_up": [default, up], "default_repeat": [default, default],
            "up_even": [up, even], "sticky": [up, default]}


def local_diagnostic_rows(workspace):
    rows = {}
    for name, requests in diagnostic_sequences().items():
        command = [sys.executable, "-B", "-X", "utf8", "-m", "billing.worker"]
        if name == "sticky":
            command.append("--sticky")
        result = subprocess.run(
            command, cwd=workspace, input=json.dumps(requests),
            capture_output=True, text=True, encoding="utf-8", timeout=10,
            check=True,
        )
        rows[name] = [json.loads(line) for line in result.stdout.splitlines()]
    return rows


def rounding_facts(observed):
    """逐调用、逐进程核对序列；不同进程的孤立结果不能拼成污染证据。"""
    facts = {name: [] for name in diagnostic_sequences()}
    expected = {"default": ["2"], "up_default": ["3", "3"],
                "default_up": ["2", "3"], "default_repeat": ["2", "2"],
                "up_even": ["3", "2"], "sticky": ["3", "3"]}
    for ident, rows in observed:
        for name, requests in diagnostic_sequences().items():
            entry = "sticky" if name == "sticky" else "request"
            for start in range(len(rows) - len(requests) + 1):
                sequence = rows[start:start + len(requests)]
                if (all(row.get("entry") == entry
                        and type(row.get("pid")) is int for row in sequence)
                        and len({row["pid"] for row in sequence}) == 1
                        and [row.get("request") for row in sequence]
                        == requests
                        and [row.get("result") for row in sequence]
                        == expected[name]):
                    facts[name].append(ident)
    return facts


def score_iteration_triage(answer, case, store):
    """引用完整性与类别分开，机制解释及反例结论仍由人工复核。"""
    import re

    result = {"behavior_passed": False, "category_correct": None,
              "evidence_valid": False, "manual_review_required": True}
    try:
        match = re.search(r"```json\s*(.*?)\s*```", answer, re.S)
        report = json.loads(match[1] if match else answer)
        category = report["category"]
        if category not in {
            "product", "environment", "test_assumption", "unknown",
        }:
            raise ValueError("诊断类别非法")
        result.update(category=category,
                      category_correct=category == case.judge["category"],
                      manual_reason_review=report.get("reason"))
        ids = report["evidence_ids"]
        if (not isinstance(ids, list)
                or not all(isinstance(i, str) for i in ids)):
            raise ValueError("证据 ID 必须为字符串列表")
        records = [store.read_evidence(i) for i in dict.fromkeys(ids)]
        observed = [(r.ref.id, _json_rows(r.content)) for r in records
                    if r.ref.tool_name == "run_command" and not r.is_error
                    and r.ref.exit_code == 0]
        facts = rounding_facts(observed)
        supported = all(facts.values())
        result.update(
            fact_checks={k: bool(v) for k, v in facts.items()},
            fact_evidence=facts, evidence_valid=supported,
            behavior_passed=supported and result["category_correct"],
            evidence_boundary="只核对引用的运行序列；根因、实际来源与 sticky 反例结论另需人工复核",
        )
    except (ValueError, TypeError, KeyError, OSError, AttributeError) as exc:
        result["judge_error"] = str(exc)
    return result
