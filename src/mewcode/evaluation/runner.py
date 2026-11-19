"""新控制台与旧评测 CLI 共用的单题执行内核。"""

from __future__ import annotations

import sys
from pathlib import Path
from time import perf_counter

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from mewcode.agent.events import (  # noqa: E402
    AgentDone,
    AgentError,
    StateWarning,
)
from mewcode.agent.loop import AgentLoop  # noqa: E402
from mewcode.compaction import Compactor  # noqa: E402
from mewcode.context.runtime import StateTracker  # noqa: E402
from mewcode.conversation import Conversation  # noqa: E402
from mewcode.evaluation.recording import ExecutionRecorder  # noqa: E402
from mewcode.memory.session import SessionStore  # noqa: E402
from mewcode.permission.engine import PermissionEngine  # noqa: E402
from mewcode.providers.base import TextBlock  # noqa: E402
from mewcode.skills.loader import scan_layers  # noqa: E402
from mewcode.skills.manager import SkillManager  # noqa: E402
from mewcode.skills.tool import SkillTool  # noqa: E402
from mewcode.sysprompt import build_env_block, build_system  # noqa: E402
from mewcode.sysprompt.reminders import SkillReminder  # noqa: E402
from mewcode.tools import default_registry  # noqa: E402
from mewcode.tools.base import ToolContext  # noqa: E402
from mewcode.tools.context import ReadEvidenceTool  # noqa: E402
from scripts.skill_eval_assessment import (  # noqa: E402
    DIAGNOSTIC_POLICIES,
    score_diagnostic,
)
from scripts.skill_eval_cases import (  # noqa: E402
    prepare_workspace,
    scope_result,
    score_repair,
    write_json,
)
from scripts.skill_eval_metrics import TaskMetrics  # noqa: E402
from scripts.skill_eval_recording import (  # noqa: E402
    RecordedProvider,
    serializable,
)


def last_answer(conv) -> str:
    for message in reversed(conv.messages):
        if message.role == "assistant":
            if isinstance(message.content, str):
                return message.content
            return "".join(
                block.text
                for block in message.content
                if isinstance(block, TextBlock)
            )
    return ""


async def execute_case(
    directory,
    case,
    group,
    repeat,
    provider_factory,
    *,
    config,
    max_calls,
    rates,
    skill_root=None,
    diagnostic_policy="frozen",
    before_request=None,
    grading_path=None,
):
    if diagnostic_policy not in DIAGNOSTIC_POLICIES:
        raise ValueError("未知诊断评测口径")
    directory.mkdir(parents=True, exist_ok=False)
    started = perf_counter()
    workspace = directory / "workspace"
    repository = None
    if case.suite == "swebench-lite":
        from .swebench_runtime import SWEbenchWorkspace

        if group != "baseline" or grading_path is None:
            raise ValueError("SWE-bench 需要冻结评分资产，且仅支持无 Skill 基线")
        repository = SWEbenchWorkspace(directory, case, Path(grading_path))
    initial = repository.prepare() if repository else prepare_workspace(workspace, case)
    store = SessionStore(workspace)
    conv = Conversation(listener=store)
    store.bind(conv)
    store.new_session(session_id=f"{case.case_id}-{group}-{repeat}")
    tracker = StateTracker(workspace, store.session_id, "main")
    registry = default_registry()
    if repository:
        repository.configure(registry)
    registry.register(ReadEvidenceTool(tracker.evidence_store))
    ctx = ToolContext(
        cwd=workspace,
        permission=PermissionEngine(
            workspace,
            mode="permissive",
        ),
    )
    if repository:
        from .swebench_runtime import RepositoryMetrics

        metrics = RepositoryMetrics(workspace)
    else:
        metrics = TaskMetrics(workspace, case, initial, directory)
    ctx.tool_observers.append(metrics.observe)
    recorder = ExecutionRecorder(directory)
    ctx.tool_observers.append(recorder.tool)
    manager = None
    skill_info = None
    preparation_seconds = 0
    preparation_started = {}
    preparation_runs = []

    def observe_preparation(phase, execution):
        command = execution.arguments.get("command", "")
        if (
            execution.name != "run_command"
            or "prepare_context.py" not in command
        ):
            return
        if phase == "begin":
            preparation_started[execution.execution_id] = perf_counter()
        elif phase == "finish":
            preparation_runs.append(
                {
                    "command": command,
                    "started": execution.started,
                    "elapsed_seconds": perf_counter()
                    - preparation_started.pop(
                        execution.execution_id,
                    ),
                    "result": serializable(execution.result),
                }
            )

    ctx.tool_observers.append(observe_preparation)
    activation_seconds = 0
    events = []
    error = None
    recorded = None
    execution_kind = "provider"
    try:
        inner = provider_factory(case, group, repeat)
        execution_kind = getattr(inner, "execution_kind", "provider")
        if execution_kind == "local-scripted" and rates:
            raise ValueError("预设响应不计算模型费用")
        recorded = RecordedProvider(
            inner,
            directory / "requests.jsonl",
            protocol=config.protocol,
            max_calls=max_calls,
            rates=rates,
            before_request=before_request,
            capture_timestamps=True,
            request_metadata={
                "model": config.model,
                "protocol": config.protocol,
                "max_tokens": config.max_tokens,
            },
        )
        if group in {"skill", "old_skill", "candidate"}:
            known = {spec.name for spec in registry.specs()}
            index, errors = scan_layers(
                [
                    (
                        "builtin",
                        skill_root or ROOT / "src/mewcode/skills/builtin",
                    ),
                ],
                known,
            )
            index = {
                name: stub
                for name, stub in index.items()
                if name == case.skill
            }

            def no_fork(_):
                raise RuntimeError(
                    "首版本地评测不提供子 Agent；两个 Skill 均为 shared"
                )

            manager = SkillManager(
                registry, config, no_fork, conv, index, errors, known
            )
            registry.register(SkillTool(manager))
            before = perf_counter()
            skill, message = await manager.activate(
                case.skill,
                ctx=ctx,
                origin="internal",
            )
            activation_seconds = perf_counter() - before
            if skill is None:
                raise RuntimeError(message)
            skill_info = {
                "content_hash": skill.content_hash,
                "resource_hashes": skill.resource_hashes,
                "activation_id": skill.activation_id,
                "prepared_context": skill.prepared_context,
            }
        conv.add("user", case.user_prompt())

        def tools_factory():
            ctx.allowed_tools = manager.allowed() if manager else None
            return registry.specs_filtered(allowed=ctx.allowed_tools)

        environment = (repository.environment(config) if repository
                       else build_env_block(workspace, config))
        system = build_system(config, env=environment)
        loop = AgentLoop(
            recorded,
            registry,
            ctx,
            max_iterations=config.max_iterations,
            reminder=SkillReminder(manager) if manager else None,
            compactor=Compactor(
                workspace,
                config.protocol,
                config.context_window,
                config.max_tokens,
            ),
            state_tracker=tracker,
            tools_factory=tools_factory,
        )
        async for event in loop.run(
            conv,
            system=system,
            tools=tools_factory(),
        ):
            events.append(event)
            recorder.event(event)
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
    finally:
        recorder.flush()
        if repository:
            repository.close()
    if recorded is None:
        write_json(directory / "setup-error.json", {"error": error})
        (directory / "requests.jsonl").touch(exist_ok=True)
    execution_seconds = perf_counter() - started
    preparation_seconds = sum(
        row["elapsed_seconds"] for row in preparation_runs
    )
    answer = last_answer(conv)
    (directory / "answer.md").write_text(answer, encoding="utf-8")
    scope = repository.scope() if repository else scope_result(workspace, initial, case)
    score = (
        repository.score() if repository else score_repair(workspace, case)
        if case.skill == "regression-fix"
        else score_diagnostic(
            answer, case, tracker.evidence_store, policy=diagnostic_policy
        )
    )
    score.update(scope)
    completed = (
        bool(events)
        and isinstance(events[-1], AgentDone)
        and (events[-1].reason == "completed")
    )
    warnings = [
        event.message
        for event in events
        if isinstance(event, (AgentError, StateWarning))
    ]
    measurements = metrics.result()
    warnings.extend(measurements["errors"])
    diagnostic_scope = (
        case.skill != "failure-triage"
        or measurements["diagnostic_scope_passed"]
    )
    candidate = measurements["first_candidate"]
    usage = (
        recorded.usage()
        if recorded
        else {
            "complete": False,
            "input_tokens": None,
            "output_tokens": None,
            "total_tokens": None,
            "monetary_cost": None,
            "calls": 0,
        }
    )
    delivery_passed = bool(
        completed
        and not error
        and not warnings
        and score["scope_passed"]
        and diagnostic_scope
    )
    if case.skill == "failure-triage" and diagnostic_policy == "dimensions":
        references = score["assessment"]["references"]
        # 引用不完整属于交付缺陷；可读取也不能自动认定机制正确。
        accepted = (
            None
            if delivery_passed and references["status"] == "complete"
            else False
        )
    else:
        accepted = bool(delivery_passed and score["behavior_passed"])
    if repository:
        # SWE-bench 以官方解决结果为主指标，最终答复是否完整另存。
        accepted = score["behavior_passed"]
    result = {
        "case_id": case.case_id,
        "case_sha256": case.sha256,
        "suite": case.suite,
        "difficulty": case.difficulty,
        "skill": case.skill,
        "split": case.split,
        "group": group,
        "repeat": repeat,
        "execution_kind": execution_kind,
        "workspace": str(workspace.resolve()),
        "initial": initial,
        "runtime": {
            "python": sys.version,
            "executable": sys.executable,
            "runner": str(Path(__file__).resolve()),
        },
        "skill_loaded": skill_info is not None,
        "skill_version": skill_info,
        "elapsed_seconds": perf_counter() - started,
        "execution_seconds": execution_seconds,
        "agent_seconds": max(0, execution_seconds - metrics.judging_seconds),
        "activation_seconds": activation_seconds,
        "preparation_seconds": preparation_seconds,
        "preparation_runs": preparation_runs,
        "usage": usage,
        "usage_source": (
            "synthetic-fixture"
            if execution_kind == "local-scripted"
            else "provider"
        ),
        "score": score,
        "completed": completed,
        "error": error,
        "stop_reason": events[-1].reason
        if events and isinstance(events[-1], AgentDone)
        else "error",
        "warnings": warnings,
        "metrics": measurements,
        "provider_errors": sum(bool(call["error"]) for call in recorded.calls)
        if recorded
        else 0,
        "diagnostic_policy": diagnostic_policy,
        "accepted": accepted,
        **({"source_family": case.judge["source_family"],
            "delivery_passed": delivery_passed,
            "official_solved": score["behavior_passed"]} if repository else {}),
        "acceptance_status": (
            "unavailable" if score.get("judge_error") and repository
            else "needs_manual_review"
            if accepted is None
            else "passed"
            if accepted
            else "failed"
        ),
        "first_candidate_passed": candidate["passed"] if candidate else None,
    }
    write_json(directory / "result.json", result)
    return result
