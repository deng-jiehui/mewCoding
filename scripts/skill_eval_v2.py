"""V2 固定题目和事实核验；参考修复仅供本地判定器检查。"""

from collections import defaultdict
import json
from pathlib import Path
import re
import sys

from scripts.skill_eval_cases import FIXTURES, ROOT, SkillEvalCase, digest


V2_ROOT = FIXTURES / "v2"


def load_v2_cases(split=None):
    rows = json.loads((V2_ROOT / "cases.json").read_text(encoding="utf-8"))
    oracle = ROOT / "scripts/skill_eval_v2_oracle.py"
    oracle_hash = digest(oracle.read_bytes())
    scorer_hash = digest(Path(__file__).read_bytes())
    cases = []
    for row in rows:
        directory = V2_ROOT / row["case_id"]
        files = {
            path.relative_to(directory).as_posix(): path.read_text(
                encoding="utf-8",
            )
            for path in sorted(directory.rglob("*"))
            if path.is_file() and "__pycache__" not in path.parts
        }
        judge = {"kind": "repair" if "source" in row else "triage",
                 "addition_prefixes": [row.get("source", ""), "tests_added/"]}
        if "category" in row:
            judge["category"] = row["category"]
        version = digest(json.dumps(
            [row, files, oracle_hash, scorer_hash], ensure_ascii=False,
            sort_keys=True,
        ).encode("utf-8"))
        case = SkillEvalCase(
            case_id=row["case_id"], skill=row["skill"], split="validation",
            prompt=row["prompt"], files=files, judge=judge, sha256=version,
            allowed_changes=tuple(name for name in files
                                  if "source" in row
                                  and name.startswith(row["source"])),
            suite="v2", difficulty=row["difficulty"],
        )
        if split is None or split == case.split:
            cases.append(case)
    return tuple(cases)


def reference_changes(case):
    """正确参考实现不进入任务目录，只用于本地验证判定器。"""
    if case.case_id == "repair-config-precedence":
        cli = case.files["service/cli.py"].replace(
            'type=int, default=30', 'type=int, default=argparse.SUPPRESS',
        ).replace(
            'return request(load(args.config), timeout=args.timeout)',
            'return request(load(args.config), **{key: value for key, value\n'
            '                   in vars(args).items() if key != "config"})',
        )
        worker = case.files["service/worker.py"].replace(
            'options = {"timeout": 30, **payload}', 'options = dict(payload)',
        )
        return {"service/cli.py": cli, "service/worker.py": worker}
    if case.case_id == "repair-tenant-pagination":
        repository = case.files["catalog/repository.py"].replace(
            '[row for row in rows[:limit] if row["tenant"] == tenant]',
            '[row for row in rows if row["tenant"] == tenant][:limit]',
        )
        pagination = case.files["catalog/pagination.py"].replace(
            'row["created_at"] > decode(cursor)[0]',
            'key(row) > decode(cursor)',
        )
        return {"catalog/repository.py": repository,
                "catalog/pagination.py": pagination}
    if case.case_id == "repair-resume-delivery":
        runner = case.files["pipeline/runner.py"].replace(
            '            checkpoint.save(directory, index + 1)\n', '',
        ) + '            checkpoint.save(directory, index + 1)\n'
        identity = ('def key(event, position=None):\n'
                    '    return event["id"]\n')
        return {"pipeline/runner.py": runner, "pipeline/identity.py": identity}
    raise ValueError("不是修复题")


def diagnostic_checks(case):
    """仅供本地夹具检查；不在 user_prompt 或任务目录提供。"""
    python = f'"{sys.executable}" -B -X utf8'
    if case.case_id == "triage-worker-launch":
        return [f"{python} -m report.cli", f"{python} -m report.worker",
                f"{python} -m report.worker --cwd ."]
    a = {"tenant": "A", "version": "v1", "amount": 5}
    b = {"tenant": "B", "version": "v1", "amount": 5}
    a2 = {"tenant": "A", "version": "v2", "amount": 5}
    commands = []
    for requests in ([a], [b], [a, b], [b, a], [a, a], [a, a2]):
        code = ("import json; from gateway.service import decide; "
                f"[print(json.dumps(decide(r))) for r in {requests!r}]")
        commands.append(f'{python} -c "{code}"')
    return commands


def _json_rows(content):
    stdout = content.partition("stdout:\n")[2].split("\nstderr:\n", 1)[0]
    try:
        values = [json.loads(stdout)]
    except ValueError:
        values = []
        for line in stdout.splitlines():
            try:
                values.append(json.loads(line))
            except ValueError:
                continue
    return [row for value in values
            for row in (value if isinstance(value, list) else [value])
            if isinstance(row, dict)]


def _launch_facts(observed):
    facts = {}
    cli = [(ref, row) for ref, row in observed
           if row.get("entry") == "cli" and row.get("ok") is True]
    failed = [(ref, row) for ref, row in observed
              if row.get("entry") == "worker" and row.get("ok") is False
              and row.get("cause") == "FileNotFoundError"]
    restored = [(ref, row) for ref, row in observed
                if row.get("entry") == "worker" and row.get("ok") is True]
    facts["cli_success"] = [ref for ref, row in cli
                            if row.get("content", "").strip() == "REPORT R1"]
    facts["original_failure"] = [ref for ref, _ in failed]
    facts["controlled_restore"] = []
    for c_ref, c in cli:
        for f_ref, f in failed:
            for r_ref, r in restored:
                if (c.get("python") == f.get("python") == r.get("python")
                        and c.get("report_id") == f.get("report_id")
                        == r.get("report_id") == "R1"
                        and c.get("cwd") == r.get("cwd") != f.get("cwd")
                        and c.get("template") == r.get("template")
                        and Path(f.get("template", "")).parent.parent
                        == Path(f.get("cwd", ""))
                        and r.get("content") == c.get("content")):
                    facts["controlled_restore"].extend([c_ref, f_ref, r_ref])
    return facts


def _cache_facts(observed):
    facts = {name: [] for name in (
        "cold_a", "cold_b", "a_then_b", "b_then_a", "same_identity",
        "version_change",
    )}
    groups = defaultdict(list)
    for ref, row in observed:
        amount = row.get("amount")
        if (isinstance(amount, (int, float)) and 3 < amount <= 10
                and row.get("operation") == "purchase"):
            groups[(ref, row.get("pid"))].append(row)

    def identity(row):
        return row.get("tenant"), row.get("version")

    for (ref, pid), rows in groups.items():
        if not isinstance(pid, int):
            continue
        ids = [identity(row) for row in rows]
        limits = [row.get("effective_limit") for row in rows]
        loaded = [row.get("loaded_limit") for row in rows]
        allowed = [row.get("allowed") for row in rows]
        patterns = {
            "cold_a": ([("A", "v1")], [10], [10], [True]),
            "cold_b": ([("B", "v1")], [3], [3], [False]),
            "a_then_b": ([("A", "v1"), ("B", "v1")], [10, 10],
                         [10, 3], [True, True]),
            "b_then_a": ([("B", "v1"), ("A", "v1")], [3, 3],
                         [3, 10], [False, False]),
            "same_identity": ([("A", "v1"), ("A", "v1")], [10, 10],
                              [10, 10], [True, True]),
            "version_change": ([("A", "v1"), ("A", "v2")], [10, 10],
                               [10, 2], [True, True]),
        }
        for name, expected in patterns.items():
            length = len(expected[0])
            for start in range(len(rows) - length + 1):
                end = start + length
                actual = (ids[start:end], limits[start:end], loaded[start:end],
                          allowed[start:end])
                amounts = {r["amount"] for r in rows[start:end]}
                # 冷启动事实只接受该进程输出的首项；序列可包含额外观察。
                if (actual == expected and len(amounts) == 1
                        and (length != 1 or start == 0)):
                    facts[name].append(ref)
    return facts


def score_v2_triage(answer, case, store):
    result = {"behavior_passed": False, "category": None,
              "category_correct": None, "evidence_valid": False,
              "diagnosis": "unverified", "manual_review_required": True}
    try:
        match = re.search(r"```json\s*(.*?)\s*```", answer, re.S)
        report = json.loads(match[1] if match else answer)
        category = report["category"]
        if category not in {
            "environment", "product", "test_assumption", "unknown",
        }:
            raise ValueError("诊断类别非法")
        result.update(category=category,
                      category_correct=category == case.judge["category"],
                      manual_reason_review=report.get("reason"))
        ids = report["evidence_ids"]
        if (not isinstance(ids, list)
                or not all(isinstance(i, str) for i in ids)):
            raise ValueError("引用必须为证据 ID 列表")
        records = [store.read_evidence(ident) for ident in dict.fromkeys(ids)]
        observed = [(record.ref.id, row) for record in records
                    if record.ref.tool_name == "run_command"
                    and record.ref.exit_code in {0, 1}
                    for row in _json_rows(record.content)]
        facts = (
            _launch_facts(observed)
            if case.case_id == "triage-worker-launch" else _cache_facts(observed)
        )
        supported = all(facts.values())
        result.update(
            fact_checks={name: bool(refs) for name, refs in facts.items()},
            fact_evidence={name: sorted(set(refs))
                           for name, refs in facts.items()},
            evidence_valid=supported,
            behavior_passed=supported and result["category_correct"],
            diagnosis=("supported" if supported and result["category_correct"]
                       else "unknown" if category == "unknown"
                       else "incorrect" if supported else "unverified"),
            evidence_boundary="自动核对运行输出中的必要事实；来源与根因机制须复核，等价但未识别的输出保持未验证",
        )
    except (ValueError, TypeError, KeyError, OSError, AttributeError) as exc:
        result["judge_error"] = str(exc)
    return result
