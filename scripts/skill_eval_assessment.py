"""T4 分维度离线复核；只读已有证据，不更改冻结评分或调用模型。"""

import argparse
import ast
from decimal import Decimal, InvalidOperation, localcontext
import json
from pathlib import Path
import re
import sys


ROOT = Path(__file__).resolve().parents[1]
for source in (ROOT, ROOT / "src"):
    if str(source) not in sys.path:
        sys.path.insert(0, str(source))

from mewcode.context.evidence import EvidenceStore  # noqa: E402
from scripts.skill_eval_cases import digest, write_json  # noqa: E402
from scripts.skill_iteration_cases import rounding_facts  # noqa: E402


POLICY = "diagnostic-dimensions-v2"
DIAGNOSTIC_POLICIES = ("dimensions", "frozen")
OBSERVATION_PARSER = "diagnostic-observations-v2"


def _values(text):
    """允许常见的观测输出形式；不执行内容，不解析 stderr。"""
    try:
        return [(json.loads(text), "json")]
    except ValueError:
        pass
    try:
        return [(ast.literal_eval(text), "python-literal")]
    except (ValueError, SyntaxError):
        pass
    values = []
    for line in text.splitlines():
        positions = [i for i in (line.find("{"), line.find("[")) if i >= 0]
        if not positions:
            continue
        raw = line[min(positions):]
        try:
            value, style = json.loads(raw), "json-with-prefix"
        except ValueError:
            try:
                value, style = ast.literal_eval(raw), "python-literal"
            except (ValueError, SyntaxError):
                continue
        values.append((value, style))
    return values


def extract_observations(content):
    stdout = content.partition("stdout:\n")[2].split("\nstderr:\n", 1)[0]
    sequences, formats = [], set()

    def visit(text, depth=0):
        # 每个子进程的 stdout 单独形成序列，不按相同 PID 跨包装拼接。
        direct = []
        for value, style in _values(text):
            formats.add(style)
            for row in value if isinstance(value, list) else [value]:
                if not isinstance(row, dict):
                    continue
                if isinstance(row.get("stdout"), str) and depth < 4:
                    if direct:
                        sequences.append({"rows": direct, "exit_code": None})
                        direct = []
                    start = len(sequences)
                    visit(row["stdout"], depth + 1)
                    for sequence in sequences[start:]:
                        sequence.setdefault("wrapper_exit_code",
                                            row.get("returncode"))
                    formats.add("nested-stdout")
                else:
                    nested = row.get("result")
                    if (isinstance(nested, dict)
                            and ("entry" in nested or "operation" in nested)):
                        # 只保留结果原字段，不从外层请求补造 PID 或观察值。
                        direct.append(nested)
                        formats.add("nested-result")
                    elif "entry" in row or "operation" in row:
                        direct.append(row)
        if direct:
            sequences.append({"rows": direct, "exit_code": None})

    visit(stdout)
    return {
        "parser_version": OBSERVATION_PARSER,
        "status": "recognized" if sequences else (
            "unrecognized" if stdout.strip() else "empty"
        ), "sequences": sequences, "formats": sorted(formats),
    }


def _rounded(amount, mode):
    with localcontext() as context:
        context.rounding = mode
        return Decimal(amount).quantize(Decimal("1"))


def rounding_core(observed):
    """只识别默认正常与同进程策略泄漏；机制和反例结论留待人工。"""
    baselines, leaks = [], []
    extended = {name: [] for name in rounding_facts([])}
    for ident, sequence in observed:
        if sequence.get("wrapper_exit_code") not in {None, 0}:
            continue
        rows = sequence["rows"]
        facts = rounding_facts([(ident, rows)])
        for name, refs in facts.items():
            extended[name].extend(refs)
        for index, row in enumerate(rows):
            if row.get("entry") != "request":
                continue
            request = row.get("request", {})
            if not isinstance(request, dict):
                continue
            try:
                amount = Decimal(request["amount"])
                value = Decimal(row["result"])
                expected = _rounded(amount, "ROUND_HALF_EVEN")
            except (InvalidOperation, KeyError, TypeError, ValueError):
                continue
            if "mode" not in request and value == expected:
                baselines.append((ident, amount))
            if request.get("mode") != "up" or type(row.get("pid")) is not int:
                continue
            for later in rows[index + 1:]:
                follow = later.get("request", {})
                if not isinstance(follow, dict):
                    continue
                if (later.get("entry") != "request"
                        or later.get("pid") != row["pid"]):
                    continue
                if "mode" in follow:
                    break
                try:
                    next_amount = Decimal(follow["amount"])
                    actual = Decimal(later["result"])
                    up = _rounded(next_amount, "ROUND_HALF_UP")
                    even = _rounded(next_amount, "ROUND_HALF_EVEN")
                except (InvalidOperation, KeyError, TypeError, ValueError):
                    continue
                if (next_amount == amount and actual == up != even
                        and later.get("rounding") == "ROUND_HALF_UP"):
                    leaks.append((ident, next_amount))
    witnesses = [(b, leak) for b, amount in baselines
                 for leak, other in leaks if amount == other]
    return {
        "minimum_evidence_observed": bool(witnesses),
        "minimum_evidence_ids": sorted({i for pair in witnesses for i in pair}),
        "extended_checks": {name: bool(refs)
                            for name, refs in extended.items()},
        "extended_checks_required": False,
        "boundary": "只表示所引运行记录包含基本现象；源码机制、约定与反例须人工复核",
    }


def assess_triage(answer, store, case_id):
    result = {
        "policy": POLICY, "parser_version": OBSERVATION_PARSER,
        "overall_status": "needs_manual_review",
        "category": {"reported": None, "role": "descriptive_only"},
        "mechanism": {"status": "needs_manual_review", "claim": None},
        "references": {"status": "none", "resolved": [], "missing": []},
        "outputs": [], "facts": {"status": "needs_manual_review"},
    }
    try:
        match = re.search(r"```json\s*(.*?)\s*```", answer, re.S)
        report = json.loads(match[1] if match else answer)
        result["category"]["reported"] = report.get("category")
        result["mechanism"]["claim"] = report.get("reason")
        ids = report.get("evidence_ids", [])
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            raise ValueError("证据引用须为字符串列表")
    except (ValueError, TypeError, AttributeError) as exc:
        result["answer_error"] = str(exc)
        return result
    observed = []
    for ident in dict.fromkeys(ids):
        try:
            record = store.read_evidence(ident)
        except (OSError, ValueError) as exc:
            result["references"]["missing"].append(ident)
            result.setdefault("reference_errors", {})[ident] = str(exc)
            continue
        result["references"]["resolved"].append(ident)
        if record.ref.tool_name != "run_command" or record.is_error:
            continue
        extracted = extract_observations(record.content)
        result["outputs"].append({"evidence_id": ident, **extracted})
        observed.extend((ident, sequence)
                        for sequence in extracted["sequences"])
    refs = result["references"]
    refs["status"] = ("incomplete" if refs["missing"] else
                      "complete" if refs["resolved"] else "none")
    if case_id == "triage-request-rounding":
        result["facts"] = rounding_core(observed)
    return result


def score_diagnostic(answer, case, store, *, policy):
    """新运行分项与历史复现显式分开，不自动裁定自由根因解释。"""
    if policy not in DIAGNOSTIC_POLICIES:
        raise ValueError("未知诊断评测口径")
    if policy == "frozen":
        from scripts.skill_eval_cases import score_triage

        return {**score_triage(answer, case, store),
                "policy": f"frozen-{case.suite}"}
    assessment = assess_triage(answer, store, case.case_id)
    return {
        "policy": POLICY, "behavior_passed": None,
        "category": assessment["category"]["reported"],
        "category_correct": None, "evidence_valid": None,
        "diagnosis": "needs_manual_review", "manual_review_required": True,
        "manual_reason_review": assessment["mechanism"]["claim"],
        "assessment": assessment,
    }


def resource_use(directory):
    path = directory / "events.jsonl"
    result = {"trace_status": "missing", "reference_attempts": [],
              "successful_reference_reads": [],
              "new_reference_exercised": None}
    if not path.exists():
        return result
    result["trace_status"] = "available"
    started = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            result["trace_status"] = "incomplete"
            continue
        if event.get("type") == "ToolCallStart":
            if event.get("name") != "read_file":
                continue
            name = event.get("input", {}).get("path")
            if not isinstance(name, str):
                continue
            name = name.replace("\\", "/")
            if "/references/" in "/" + name:
                started[event["id"]] = name
                result["reference_attempts"].append(name)
        elif (event.get("type") == "ToolCallEnd"
              and event.get("id") in started
              and event.get("result", {}).get("is_error") is False):
            result["successful_reference_reads"].append(started[event["id"]])
    if result["trace_status"] == "available":
        result["new_reference_exercised"] = any(
            name.endswith(("/stateful.md", "/verification.md"))
            for name in result["successful_reference_reads"]
        )
    return result


def assess_batch(batch, output):
    batch, output = Path(batch).resolve(), Path(output).resolve()
    if output == batch or output.is_relative_to(batch):
        raise ValueError("复核输出须位于原批次之外")
    originals = {p.relative_to(batch).as_posix(): digest(p.read_bytes())
                 for p in batch.rglob("*") if p.is_file()}
    rows = []
    for path in sorted(batch.glob("*/*/result.json")):
        row = json.loads(path.read_text(encoding="utf-8"))
        if row.get("skill") != "failure-triage":
            continue
        session = f'{row["case_id"]}-{row["group"]}-{row["repeat"]}'
        store = EvidenceStore(Path(row["workspace"]), session, "main")
        answer = (path.parent / "answer.md").read_text(encoding="utf-8")
        rows.append({
            "case_id": row["case_id"], "group": row["group"],
            "original_accepted": row["accepted"],
            "original_score": row["score"], "usage": row.get("usage"),
            "assessment": assess_triage(answer, store, row["case_id"]),
            "resource_use": resource_use(path.parent),
        })
    unchanged = all(digest((batch / name).read_bytes()) == sha
                    for name, sha in originals.items())
    if not unchanged:
        raise ValueError("原批次变化，停止写入复核")
    output.mkdir(parents=True, exist_ok=False)
    result = {"policy": POLICY, "parser_version": OBSERVATION_PARSER,
              "post_hoc": True, "model_calls_added": 0,
              "original_files_unchanged": unchanged,
              "original_files": originals, "rows": rows}
    write_json(output / "assessment.json", result)
    lines = ["# T4 诊断分维度复核", "", "仅解释旧轨迹，不是新实验或新成绩。",
             "机制与反例待人工判定；类别不作为独立通过门槛。", "",
             "| 题目 / 组别 | 原总验收 | 引用 | 基本现象 | 机制 |",
             "| --- | --- | --- | --- | --- |"]
    for row in rows:
        item = row["assessment"]
        lines.append(
            f'| {row["case_id"]} / {row["group"]} | '
            f'{row["original_accepted"]} | {item["references"]["status"]} | '
            f'{item["facts"].get("minimum_evidence_observed", "待人工")} | '
            '待人工 |',
        )
    (output / "assessment.md").write_text("\n".join(lines) + "\n",
                                          encoding="utf-8")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    assess_batch(args.batch, args.output)
    print(args.output.resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
