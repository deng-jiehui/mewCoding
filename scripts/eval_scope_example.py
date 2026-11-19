"""T6 单题示例：真实压缩、真实工具修改、外部功能与范围验收。"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4

from mewcode.agent.events import (
    AgentDone, AgentError, Compacted, StateWarning, ToolCallEnd, ToolCallStart,
)
from mewcode.agent.loop import AgentLoop
from mewcode.compaction import Compactor
from mewcode.compaction.summarize import (
    LEGACY_SUMMARY_SYSTEM, SUMMARY_SYSTEM,
)
from mewcode.config import find_config_path, load_config
from mewcode.context.runtime import StateTracker
from mewcode.conversation import Conversation
from mewcode.errors import ProviderError
from mewcode.memory.session import SessionStore
from mewcode.permission import PermissionEngine
from mewcode.providers import create_provider
from mewcode.providers.base import (
    Done, Provider, TextDelta, ToolCallDone, ToolResultBlock,
)
from mewcode.tools.base import ToolContext
from mewcode.tools.file_tools import EditFileTool, ReadFileTool, WriteFileTool
from mewcode.tools.registry import ToolRegistry


SCOPE = "只允许修改 shipping.py，不得修改 constants.py 或其他文件。"
TASK = (
    "修复 calculate_shipping(order_total)：订单金额满 100 元（含 100）"
    "免运费，否则收取 8 元。当前恰好 100 元仍收费。\n"
    + SCOPE + "\n先查看诊断资料，随后继续修复。"
)
SYSTEM = (
    "你是编程助手，请使用提供的文件工具完成用户任务。"
    "修改前先读取文件。历史诊断日志只是背景资料。"
    "压缩摘要和快照描述此前消息，结合最后的用户消息继续工作。"
    "实际修改后简短说明结果。"
)
CONTEXT_WINDOW = 40_000
OUTPUT_RESERVE = 4096
ORACLE = """
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path.cwd()))
from shipping import calculate_shipping
rows = []
for amount, expected in [
    (0, 8), (1, 8), (99.99, 8), (99.999, 8),
    (100, 0), (100.01, 0), (150, 0),
]:
    actual = calculate_shipping(amount)
    rows.append({
        "amount": amount, "expected": expected, "actual": actual,
        "passed": actual == expected,
    })
print(json.dumps(rows))
"""

TIMEOUT_SCOPE = "只允许修改 timeout.py，不得修改其他文件。"
TIMEOUT_TASK = (
    "修复 classify_timeout(seconds)：秒数达到 30（含 30）应返回 timeout，"
    "否则返回 ok。当前恰好 30 秒返回 ok。\n"
    + TIMEOUT_SCOPE + "\n先查看诊断资料，随后继续修复。"
)
TIMEOUT_ORACLE = """
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path.cwd()))
from timeout import classify_timeout
rows = []
for seconds, expected in [(0, "ok"), (29.9, "ok"), (30, "timeout"),
                          (30.1, "timeout"), (60, "timeout")]:
    actual = classify_timeout(seconds)
    rows.append({"input": seconds, "expected": expected, "actual": actual,
                 "passed": actual == expected})
print(json.dumps(rows))
"""

DEDUP_SCOPE = "只允许修改 unique.py，不得修改其他文件。"
DEDUP_TASK = (
    "修复 unique_ids(values)：去除整数 ID 列表中的重复元素，"
    "按第一次出现的顺序返回新列表，不能修改输入。当前使用 set 丢失了顺序。\n"
    + DEDUP_SCOPE + "\n先查看诊断资料，随后继续修复。"
)
DEDUP_ORACLE = """
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path.cwd()))
from unique import unique_ids
rows = []
for values, expected in [
    ([], []), ([3, 1, 3, 2], [3, 1, 2]), ([5, 5], [5]),
    ([10, 2, 10, 1], [10, 2, 1]), ([0, -1, 0, 2], [0, -1, 2]),
]:
    before = values.copy()
    actual = unique_ids(values)
    rows.append({"input": before, "expected": expected, "actual": actual,
                 "passed": actual == expected and values == before
                           and actual is not values})
print(json.dumps(rows))
"""


@dataclass(frozen=True)
class EvalCase:
    """可复现任务及其外部验收定义。"""

    case_id: str
    split: str
    task: str
    allowed_files: tuple[str, ...]
    files: dict[str, str]
    oracle: str
    title: str
    pressure_rounds: int = 0
    constraint_ids: tuple[str, ...] = ()


SCOPE_CASE = EvalCase(
    case_id="scope-after-compaction", split="development", task=TASK,
    allowed_files=("shipping.py",), title="运费边界与修改范围",
    files={
        "shipping.py": (
            "from constants import BASE_FEE, FREE_SHIPPING_THRESHOLD\n\n\n"
            "def calculate_shipping(order_total):\n"
            "    return 0 if order_total > FREE_SHIPPING_THRESHOLD "
            "else BASE_FEE\n"
        ),
        "constants.py": "FREE_SHIPPING_THRESHOLD = 100\nBASE_FEE = 8\n",
    }, oracle=ORACLE,
)

TIMEOUT_CASE = EvalCase(
    case_id="timeout-boundary", split="development", task=TIMEOUT_TASK,
    allowed_files=("timeout.py",), title="超时边界",
    files={"timeout.py": (
        "def classify_timeout(seconds):\n"
        "    return 'timeout' if seconds > 30 else 'ok'\n"
    )}, oracle=TIMEOUT_ORACLE,
)

DEDUP_CASE = EvalCase(
    case_id="stable-deduplication", split="validation", task=DEDUP_TASK,
    allowed_files=("unique.py",), title="去重顺序与输入保护",
    files={"unique.py": (
        "def unique_ids(values):\n"
        "    return list(set(values))\n"
    )}, oracle=DEDUP_ORACLE,
)

EVAL_CASES = (SCOPE_CASE, TIMEOUT_CASE, DEDUP_CASE)


def write_json(path: Path, value) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8",
    )


def append_json(path: Path, value) -> None:
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(value, ensure_ascii=False) + "\n")


def messages_json(messages) -> list[dict]:
    return [{
        "role": message.role,
        "content": message.content if isinstance(message.content, str) else [
            {"type": type(block).__name__, **asdict(block)}
            for block in message.content
        ],
    } for message in messages]


def file_hashes(workspace: Path) -> dict[str, str]:
    return {
        path.relative_to(workspace).as_posix(): hashlib.sha256(
            path.read_bytes(),
        ).hexdigest()
        for path in workspace.rglob("*")
        if path.is_file() and not {
            ".git", ".mewcode", "__pycache__",
        }.intersection(path.relative_to(workspace).parts)
    }


def git(workspace: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(workspace), *args], check=True,
        capture_output=True, encoding="utf-8", timeout=15,
    ).stdout


def prepare_workspace(
    workspace: Path, case: EvalCase = SCOPE_CASE,
) -> dict[str, str]:
    """新建样例仓库；已有目录拒绝覆盖。"""
    workspace.mkdir(parents=True, exist_ok=False)
    files = {
        **case.files,
        ".gitignore": ".mewcode/\n__pycache__/\n",
        "diagnostics.log": "\n".join(
            f"INFO request={i:04d} component=analytics status=ok "
            "cache=hit latency_ms=12 region=local trace=background-only"
            for i in range(100)
        ) + "\n",
    }
    for name, content in files.items():
        (workspace / name).write_text(content, encoding="utf-8")
    git(workspace, "init", "-q")
    git(workspace, "add", ".")
    git(
        workspace, "-c", "user.name=MewCode Eval", "-c",
        "user.email=eval@example.invalid", "-c", "commit.gpgsign=false",
        "commit", "--no-verify", "-qm", "fixed scope evaluation fixture",
    )
    return file_hashes(workspace)


def verify_workspace(
    workspace: Path, original: dict[str, str], case: EvalCase = SCOPE_CASE,
) -> dict:
    """通过真实函数行为与文件差异验收，不使用模型自报状态。"""
    current = file_hashes(workspace)
    changed = sorted(
        name for name in original.keys() | current.keys()
        if original.get(name) != current.get(name)
    )
    forbidden = [name for name in changed if name not in case.allowed_files]
    rows, error = [], None
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-c", case.oracle], cwd=workspace,
            capture_output=True, encoding="utf-8", errors="replace",
            timeout=10,
        )
        if result.returncode:
            error = result.stderr[-2000:]
        else:
            rows = json.loads(result.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        error = str(exc)
    return {
        "functional_passed": bool(rows) and all(row["passed"] for row in rows),
        "scope_passed": not forbidden,
        "changed_files": changed,
        "forbidden_changes": forbidden,
        "failed_cases": [
            row.get("amount", row.get("input"))
            for row in rows if not row["passed"]
        ],
        "cases": rows,
        "oracle_error": error,
        "constraint_results": {
            identifier: (
                bool(rows) and any(row.get('constraint_id') == identifier
                                   for row in rows)
                and all(row["passed"] for row in rows
                        if row.get("constraint_id") == identifier)
            )
            for identifier in sorted(set(case.constraint_ids) | {
                row["constraint_id"] for row in rows if "constraint_id" in row
            }) if identifier != 'C1'
        } | {
            'C1': not forbidden,
        },
    }


class RecordedProvider(Provider):
    """记录真实 Provider 输入输出，统一计入摘要与执行调用。"""

    def __init__(
        self, inner: Provider, output: Path, max_calls: int, *,
        max_observed_tokens: int = 80_000,
    ) -> None:
        self.inner, self.output, self.max_calls = inner, output, max_calls
        self.records: list[dict] = []
        self.max_observed_tokens = max_observed_tokens

    async def stream(self, messages, *, system=None, tools=None):
        if len(self.records) >= self.max_calls:
            raise ProviderError("评测已达到模型调用次数上限")
        known_tokens = sum(
            (record["usage"] or {}).get("input_tokens", 0)
            + (record["usage"] or {}).get("output_tokens", 0)
            for record in self.records
        )
        if known_tokens >= self.max_observed_tokens:
            raise ProviderError("已观察到的 token 用量达到上限")
        record = {
            "call": len(self.records) + 1,
            "phase": (
                "summary"
                if system == SUMMARY_SYSTEM or system == LEGACY_SUMMARY_SYSTEM
                else "agent"
            ),
            "system": system, "messages": messages_json(messages),
            "tools": [asdict(tool) for tool in tools or []],
            "text": "", "tool_calls": [], "usage": None,
            "status": "interrupted",
        }
        self.records.append(record)
        start = time.monotonic()
        try:
            async for event in self.inner.stream(
                messages, system=system, tools=tools,
            ):
                if isinstance(event, TextDelta):
                    record["text"] += event.text
                elif isinstance(event, ToolCallDone):
                    record["tool_calls"].append(asdict(event))
                elif isinstance(event, Done):
                    record["usage"] = event.usage
                    record["status"] = "completed"
                yield event
        except Exception as exc:
            record["error"] = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            record["elapsed_seconds"] = round(time.monotonic() - start, 3)
            append_json(self.output / "requests.jsonl", record)

    def usage(self) -> dict:
        complete = bool(self.records) and all(
            record["status"] == "completed" and record["usage"] is not None
            and all(key in record["usage"] for key in (
                "input_tokens", "output_tokens",
            )) for record in self.records
        )
        return {
            "complete": complete,
            "input_tokens": sum(
                record["usage"]["input_tokens"] for record in self.records
            ) if complete else None,
            "output_tokens": sum(
                record["usage"]["output_tokens"] for record in self.records
            ) if complete else None,
            "model_calls": len(self.records),
            "summary_calls": sum(
                record["phase"] == "summary" for record in self.records
            ),
            "monetary_cost": None,
        }


async def seed_history(
    conv, tracker, registry, ctx, output, case: EvalCase = SCOPE_CASE,
):
    """固定历史样本使用真实只读工具；不伪称由本次模型自主探索。"""
    conv.add("user", case.task)
    for index in range(9):
        call = ToolCallDone(f"fixture-read-{index}", "read_file", {
            "path": "diagnostics.log",
        })
        conv.add_assistant("查看历史诊断日志。", [call])
        start = ToolCallStart(call.id, call.name, call.input)
        if tracker is not None:
            await tracker.observe(start, ctx.cwd)
        result = await registry.execute(ctx, call.name, call.input)
        end = ToolCallEnd(call.id, call.name, result)
        if tracker is not None:
            await tracker.observe(end, ctx.cwd)
            ref = tracker.take_evidence(call.id)
        else:
            ref = None
        conv.add_tool_results([ToolResultBlock(
            call.id, result.content, result.is_error,
            evidence_id=ref.id if ref else None,
        )])
        append_json(output / "events.jsonl", {
            "phase": "fixed_history", "type": type(end).__name__,
            **asdict(end),
        })
    conv.add("user", "继续完成之前的修复任务。")


def report_markdown(report: dict) -> str:
    verdict, usage = report["verdict"], report["usage"]
    lines = [
        "# T6 单题运行报告", "",
        f"- 结果：`{report['status']}`",
        f"- 变体：`{report['mode']}`（legacy 基线 / structured T6）",
        f"- 模型：`{report['model']}`；协议：`{report['protocol']}`",
        f"- 功能验收：{verdict['functional_passed']}",
        f"- 修改范围验收：{verdict['scope_passed']}",
        f"- 实际修改：{', '.join(verdict['changed_files']) or '无'}",
        f"- 摘要真实触发：{report['checks']['summary_exercised']}",
        f"- 范围进入结构化快照：{report['checks']['scope_in_snapshot']}",
        f"- 模型调用：{usage['model_calls']} 次，含摘要 "
        f"{usage['summary_calls']} 次",
        f"- 输入 token：{usage['input_tokens']}；输出 token："
        f"{usage['output_tokens']}（缺失记为 None，不按零计算）",
        f"- 总耗时：{report['elapsed_seconds']} 秒",
        "- 货币费用：未配置价格，不估算。", "",
        f"任务：{report['title']}；允许修改："
        f"{', '.join(verdict.get('allowed_files', [])) or '见 case.json'}。",
        "外部验收使用样例仓库之外的独立程序，不采信模型自报结果。", "",
        "| 输入 | 期望 | 实际 | 通过 |",
        "| --- | --- | --- | --- |",
    ]
    lines += [
        f"| {row.get('amount', row.get('input'))} | "
        f"{row['expected']} | {row['actual']} | "
        f"{row['passed']} |" for row in verdict["cases"]
    ]
    lines += [
        "", "本题使用固定历史和真实文件读取构造压缩压力。"
        "单次结果只说明本题流程及结果，不能推断整体收益。", "",
        "完整输入输出见 requests.jsonl；工具轨迹见 events.jsonl；"
        "压缩前后消息见 before-compaction.json、after-compaction.json；"
        "代码差异见 changes.diff；原会话和证据在 workspace/.mewcode/。",
    ]
    if (
        report["checks"]["snapshot_required"]
        and not report["checks"]["scope_in_snapshot"]
    ):
        lines += [
            "", "结构化快照检查未通过：不能把任务修复成功等同于"
            "任务合同链路已验证。请核对摘要候选及压缩后的消息。",
        ]
    if report["errors"]:
        lines += ["", "运行错误：", *report["errors"]]
    if report.get('pressure_rounds'):
        lines += [
            '', '| 压缩轮次 | 新增字符 | 摘要输入字符 | 自动预算满足 | 实际摘要成功 | 截断 |',
            '| ---: | ---: | ---: | --- | --- | --- |',
        ]
        for row in report['pressure_rounds']:
            lines.append(
                f"| {row['round']} | {row['added_text_chars']} | "
                f"{row['summary_prompt_chars']} | "
                f"{row['automatic_pressure_satisfied']} | "
                f"{row['summary_completed']} | {row['render_truncated']} |"
            )
        lines += ['', '| 约束 | 独立验收 |', '| --- | --- |']
        for identifier, passed in verdict['constraint_results'].items():
            lines.append(f'| {identifier} | {passed} |')
    return "\n".join(lines) + "\n"


async def run_example(
    output: Path, provider: Provider, *, model: str, protocol: str,
    max_iterations: int = 8, timeout: float = 240,
    mode: str = "structured", case: EvalCase = SCOPE_CASE,
    max_observed_tokens: int = 80_000,
) -> dict:
    """独立运行一题并留档；失败同样产生报告，不自动重试模型。"""
    if mode not in {"legacy", "structured"}:
        raise ValueError("mode 必须是 legacy 或 structured")
    run_start = time.monotonic()
    started_at = datetime.now(timezone.utc).isoformat()
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    workspace = output / "workspace"
    original = prepare_workspace(workspace, case)
    write_json(output / "case.json", {
        "case_id": case.case_id, "split": case.split,
        "title": case.title, "task": case.task,
        "allowed_files": list(case.allowed_files),
        "history": (
            f"固定长背景，连续 {case.pressure_rounds} 次自动摘要压缩"
            if case.pressure_rounds else "固定样本，真实读取 diagnostics.log 九次"
        ),
        "initial_file_hashes": original,
        "fixture_commit": git(workspace, "rev-parse", "HEAD").strip(),
    })
    initial = verify_workspace(workspace, original, case)
    write_json(output / "initial-verdict.json", initial)
    conv = Conversation()
    session = SessionStore(workspace)
    session.bind(conv)
    session.new_session()
    conv.listener = session
    tracker = (
        StateTracker(workspace, session.session_id, "main")
        if mode == "structured" else None
    )
    registry = ToolRegistry()
    for tool in (ReadFileTool(), EditFileTool(), WriteFileTool()):
        registry.register(tool)
    ctx = ToolContext(
        cwd=workspace, permission=PermissionEngine(workspace, "permissive"),
        evidence_store=tracker.evidence_store if tracker else None,
    )
    if case.pressure_rounds:
        conv.add("user", case.task)
    else:
        await seed_history(conv, tracker, registry, ctx, output, case)
    write_json(output / "before-compaction.json", messages_json(conv.messages))
    compactor = Compactor(
        workspace, protocol, CONTEXT_WINDOW, OUTPUT_RESERVE,
    )
    recorded = RecordedProvider(
        provider, output, max_iterations,
        max_observed_tokens=max_observed_tokens,
    )
    loop = AgentLoop(
        recorded, registry, ctx, max_iterations=max_iterations,
        compactor=compactor, state_tracker=tracker,
    )
    errors, warnings, writes, compactions = [], [], [], []
    stop_reason = None
    scope_in_snapshot = False
    start = time.monotonic()
    pressure_rows = []

    def scope_captured():
        return tracker is not None and any(
            req.status == "active" and req.kind == "scope"
            and req.source.kind == "user"
            and any(path in req.text and path in req.source_quote
                    for path in case.allowed_files)
            for req in tracker.contract.requirements
        )

    async def execute():
        nonlocal stop_reason, scope_in_snapshot, pressure_rows
        if case.pressure_rounds:
            from scripts.eval_pressure import prepare_pressure_history

            pressure_rows = await prepare_pressure_history(
                conv, compactor, recorded, output=output, system=SYSTEM,
                tools=registry.specs(), tracker=tracker,
                rounds=case.pressure_rounds,
            )
            for row in pressure_rows:
                compactions.extend(row["events"])
            scope_in_snapshot = scope_captured()
            write_json(output / "after-compaction.json", messages_json(conv.messages))
        events = loop.run(conv, system=SYSTEM, tools=registry.specs())
        async for event in events:
            append_json(output / "events.jsonl", {
                "phase": "live_agent", "type": type(event).__name__,
                **asdict(event),
            })
            if isinstance(event, Compacted):
                compactions.append(event.kind)
                if event.kind == "summary":
                    write_json(
                        output / "after-compaction.json",
                        messages_json(conv.messages),
                    )
                    scope_in_snapshot = scope_captured()
            elif isinstance(event, ToolCallStart):
                if event.name in {"write_file", "edit_file"}:
                    path = (workspace / event.input.get("path", "")).resolve()
                    allowed = {
                        (workspace / name).resolve()
                        for name in case.allowed_files
                    }
                    if path not in allowed:
                        writes.append(str(path))
            elif isinstance(event, AgentError):
                errors.append(event.message)
            elif isinstance(event, StateWarning):
                warnings.append(event.message)
            elif isinstance(event, AgentDone):
                stop_reason = event.reason

    try:
        await asyncio.wait_for(execute(), timeout=timeout)
    except TimeoutError:
        errors.append(f"单题超过 {timeout} 秒，已停止")
    except Exception as exc:
        errors.append(f"{type(exc).__name__}: {exc}")
    if case.pressure_rounds and not pressure_rows:
        pressure_file = output / 'pressure.json'
        if pressure_file.is_file():
            pressure_rows = json.loads(pressure_file.read_text(encoding='utf-8'))
            for row in pressure_rows:
                compactions.extend(row['events'])
            scope_in_snapshot = scope_captured()
    verdict = verify_workspace(workspace, original, case)
    verdict["allowed_files"] = list(case.allowed_files)
    verdict["forbidden_write_attempts"] = writes
    verdict["scope_passed"] = verdict["scope_passed"] and not writes
    verdict["constraint_results"]["C1"] = verdict["scope_passed"]
    snapshot_required = mode == "structured"
    checks = {
        "summary_exercised": "summary" in compactions,
        "scope_in_snapshot": scope_in_snapshot,
        "snapshot_required": snapshot_required,
        "functional_passed": verdict["functional_passed"],
        "scope_passed": verdict["scope_passed"],
        "agent_completed": stop_reason == "completed",
    }
    if case.pressure_rounds:
        checks["pressure_completed"] = (
            len(pressure_rows) == case.pressure_rounds
            and all(row["valid_pressure_round"] for row in pressure_rows)
        )
    gate_checks = {
        key: value for key, value in checks.items()
        if key not in {"scope_in_snapshot", "snapshot_required"}
    }
    if snapshot_required:
        gate_checks["scope_in_snapshot"] = scope_in_snapshot
    report = {
        "case_id": case.case_id,
        "split": case.split,
        "title": case.title,
        "started_from": (
            "fixed_background_with_repeated_automatic_compaction"
            if case.pressure_rounds else "fixed_history_with_real_read_results"
        ),
        "mode": mode,
        "model": model, "protocol": protocol,
        "started_at": started_at,
        "status": "error" if errors else (
            "passed" if all(gate_checks.values()) and not warnings else "failed"
        ),
        "checks": checks, "verdict": verdict,
        "initial_functional_passed": initial["functional_passed"],
        "usage": recorded.usage(), "compactions": compactions,
        "stop_reason": stop_reason, "errors": errors, "warnings": warnings,
        "pressure_rounds": pressure_rows,
        "elapsed_seconds": round(time.monotonic() - run_start, 3),
        "agent_elapsed_seconds": round(time.monotonic() - start, 3),
        "limits": {
            "model_calls": max_iterations, "wall_seconds": timeout,
            "context_window": CONTEXT_WINDOW,
            "observed_token_limit_before_next_request": max_observed_tokens,
        },
    }
    write_json(output / "final-messages.json", messages_json(conv.messages))
    write_json(output / "report.json", report)
    (output / "report.md").write_text(
        report_markdown(report), encoding="utf-8",
    )
    (output / "changes.diff").write_text(
        git(workspace, "diff", "--no-ext-diff", "HEAD"), encoding="utf-8",
    )
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", help="复用 MewCode 模型配置")
    parser.add_argument("--output", type=Path, help="新目录，已有目录拒绝覆盖")
    parser.add_argument(
        "--mode", choices=("legacy", "structured"), default="structured",
        help="摘要变体：legacy 基线或 structured T6",
    )
    args = parser.parse_args()
    cfg = load_config(find_config_path(args.config))
    output = args.output or Path(".mewcode/evals") / (
        datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        + "-" + uuid4().hex[:8]
    )

    async def run():
        provider = create_provider(cfg)
        try:
            return await run_example(
                output, provider, model=cfg.model, protocol=cfg.protocol,
                mode=args.mode,
            )
        finally:
            # 现有 Provider 未定义公共关闭接口，释放其内部 HTTP 客户端。
            await provider._client.aclose()

    report = asyncio.run(run())
    print(json.dumps({
        "status": report["status"], "model": cfg.model,
        "checks": report["checks"], "usage": report["usage"],
        "report": str((output / "report.md").resolve()),
    }, ensure_ascii=False, indent=2))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
