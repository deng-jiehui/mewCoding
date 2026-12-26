"""用真实 AgentLoop 处理公开仓库问题。默认本机推理，不在宿主执行被测源码。"""

from __future__ import annotations

import argparse
import asyncio
import difflib
import hashlib
import subprocess
from dataclasses import asdict
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from time import monotonic
from urllib.parse import urlsplit

from mewcode.agent.events import AgentDone, TextOut, ThinkOut
from mewcode.agent.loop import AgentLoop
from mewcode.compaction import Compactor
from mewcode.conversation import Conversation
from mewcode.evaluation.horizon.freeze import endpoint_type, runtime_digest
from mewcode.evaluation.horizon.runner import (
    CheckArgs,
    Limits,
    Metered,
    configuration,
    model_client,
    save,
)
from mewcode.evaluation.horizon.scoring import InfrastructureError, resolve_image
from mewcode.evaluation.horizon.suite import encode
from mewcode.evolution.adaptation import LearningTurn, LocalLearning
from mewcode.permission.engine import PermissionEngine, Verdict
from mewcode.permission.rules import Rule
from mewcode.subagent.coordination import Collaboration
from mewcode.sysprompt import build_system
from mewcode.tools import Tool, ToolContext, ToolResult, default_registry
from mewcode.turn import TurnState

from .cases import ALL_CASES, CASES, LONG, Case, LongPin, validate_filename
from .grader import grade, public_methods


def permissions(root: Path, names: set[str], *, source="django"):
    directories = {
        str(parent) for name in names for parent in PurePosixPath(name).parents
    }

    class Policy(PermissionEngine):
        async def decide(self, tool, arguments, ask, *, cwd=None):
            which = tool.name
            name = (arguments.get("path") or ".").replace("\\", "/").removeprefix(
                "./"
            ) or "."
            if which in {"read_file", "edit_file", "write_file"}:
                try:
                    validate_filename(
                        name, writable=which != "read_file", source=source
                    )
                except ValueError:
                    return Verdict("deny", f"仅允许读取原仓库或修改已有 {source} 源码")
                if name not in names:
                    return Verdict("deny", "没有此项目文件")
            if which in {"search_code", "find_files"}:
                if name not in directories and name not in names:
                    return Verdict("deny", "搜索范围仅限公开任务仓库")
                if which == "find_files":
                    glob = str(arguments.get("pattern", "")).replace("\\", "/")
                    if ":" in glob or glob.startswith("/") or ".." in glob.split("/"):
                        return Verdict("deny", "不能访问仓库外路径")
            if which == "run_command" and arguments.get("command") != "check":
                return Verdict("deny", "仅允许 check")
            return await super().decide(tool, arguments, ask, cwd=cwd)

    policy = Policy(root, mode="strict")
    for name in (
        "read_file",
        "edit_file",
        "write_file",
        "search_code",
        "find_files",
        "run_command",
        "update_plan",
    ):
        policy.rules.add_session(Rule("allow", name, "*", "session"))
    return policy


def make_patch(original: dict[str, bytes], changed: dict[str, bytes]):
    lines = []
    for name, data in sorted(changed.items()):
        a = original[name].decode("utf-8").splitlines(True)
        b = data.decode("utf-8").splitlines(True)
        for line in difflib.unified_diff(a, b, "a/" + name, "b/" + name):
            lines.append(
                line
                if line.endswith("\n")
                else line + "\n\\ No newline at end of file\n"
            )
    return "".join(lines)


def prompt_for(task: Case):
    display = "Django" if task.source == "django" else task.source
    return (
        f"请在当前 {display} 仓库实际修复以下问题，保留原有行为。可以阅读源码、已有测试和文档。"
        f"只允许修改 {task.source}/ 下已有的 Python 源文件。仅可通过 run_command 的 check "
        "命令运行相关的原仓库测试。尽量用 search_code 定位，再按 offset、limit 分段读取。"
        "完成后报告修改和验证情况。\n\n" + task.record["problem_statement"]
    )


def collect_changes(task: Case, root: Path, names: set[str]):
    changes = {}
    for name in names:
        if name.startswith(task.source + "/") and name.endswith(".py"):
            data = (root / name).read_bytes()
            old = task.base[name]
            if data.replace(b"\r\n", b"\n") != old.replace(b"\r\n", b"\n"):
                validate_filename(name, writable=True, source=task.source)
                changes[name] = data.replace(b"\r\n", b"\n")
    return changes


class PublicTests(Tool):
    name = "run_command"
    description = (
        "唯一命令为 check。只运行须保留的原仓库回归，通过不代表已实现目标行为。"
    )
    params_model = CheckArgs
    sandbox_path_param = None

    def __init__(self, task, names, image):
        self.task, self.names, self.image = task, names, image
        if isinstance(task.pin, LongPin):
            self.description = (
                "唯一命令为 check。在隔离环境运行原有回归，不能更改测试文件。"
            )
        self.methods = None
        self.cache = {}
        self.failed = False

    async def run(self, ctx, command):
        if command != "check":
            return ToolResult("仅支持 check", is_error=True)
        edits = collect_changes(self.task, ctx.cwd, self.names)
        key = hashlib.sha256(make_patch(self.task.base, edits).encode()).hexdigest()
        if key not in self.cache:
            try:
                if self.methods is None and not isinstance(self.task.pin, LongPin):
                    self.methods = await asyncio.to_thread(
                        public_methods, self.task, self.image
                    )
                self.cache[key] = await asyncio.to_thread(
                    grade,
                    self.task,
                    edits,
                    self.image,
                    visible=True,
                    methods=self.methods,
                )
            except InfrastructureError:
                self.failed = True
                return ToolResult("回归列表或容器不可用", is_error=True)
        result = self.cache[key]
        return ToolResult(
            result["log"],
            is_error=not result["ok"],
            executed=True,
            exit_code=int(not result["ok"]),
        )


async def solve(task, config, limits, image, options, folder):
    folder.mkdir()
    limits.new_stage()
    prompt = prompt_for(task)
    start = monotonic()
    with TemporaryDirectory(prefix="mew-swe-") as tmp:
        root = Path(tmp) / "repo"
        root.mkdir()
        names = task.populate(root)
        registry = default_registry()
        registry.unregister("run_command")
        checker = PublicTests(task, names, image)
        registry.register(checker)
        ctx = ToolContext(
            root,
            permission=permissions(root, names, source=task.source),
            turn=TurnState(),
        )
        conv = Conversation()
        conv.add("user", prompt)
        profile = LocalLearning(Path(tmp) / "profile", root)
        env = "Django 公开任务仓库根目录为 .，Python 3.12。使用相对路径。"
        if isinstance(task.pin, LongPin):
            env = f"{task.source} 公开任务仓库根目录为 .，Python {task.pin.python}。使用相对路径。测试文件只读。"
        system = build_system(config, env=env)
        reason = "error"
        async with model_client(config) as client:
            model = Metered(
                config,
                client,
                limits,
                root,
                connect_retries=getattr(options, "connect_retries", 0),
            )
            loop = AgentLoop(
                model,
                registry,
                ctx,
                max_iterations=options.stage_calls,
                compactor=Compactor(
                    root, config.protocol, options.context_window, options.max_tokens
                ),
                collaboration=Collaboration(config, prompt),
                learning=LearningTurn(profile, prompt)
                if config.adaptive_learning
                else None,
                verification_commands=("check",),
                verification_trusted=True,
            )
            with (folder / "events.jsonl").open("x", encoding="utf-8") as log:
                try:
                    async with asyncio.timeout(options.timeout) as deadline:
                        async for event in loop.run(
                            conv, system=system, tools=registry.specs()
                        ):
                            if isinstance(event, (TextOut, ThinkOut)):
                                continue
                            if isinstance(event, AgentDone):
                                reason = event.reason
                            log.write(
                                encode({"kind": type(event).__name__, **asdict(event)})
                                + "\n"
                            )
                            log.flush()
                    if deadline.expired():
                        reason = "timeout"
                except TimeoutError:
                    reason = "timeout"
                finally:
                    await ctx.session.aclose()
        if limits.blocked and reason == "error":
            reason = "budget"
        edits = collect_changes(task, root, names)
        if checker.failed or model.failures:
            reason = "unavailable"
        patch = make_patch(task.base, edits)
        (folder / "model.patch").write_bytes(patch.encode())
        score = None
        if reason != "unavailable":
            try:
                score = await asyncio.to_thread(grade, task, edits, image)
            except InfrastructureError:
                reason = "unavailable"
    row = {
        "case_id": task.name,
        "case_sha256": task.pin.record,
        "artifact_path": folder.name,
        "group": options.group,
        "stop_reason": reason,
        "requests": len(model.calls),
        "completed": reason == "completed",
        "accepted": score["resolved"] and reason == "completed" if score else None,
        "execution_status": "completed"
        if reason == "completed"
        else "error"
        if reason in {"error", "unavailable"}
        else "interrupted",
        "score": score,
        "changed_files": sorted(edits),
        "calls": model.calls,
        "coordination": ctx.turn.coordination.model_dump(mode="json"),
        "elapsed": round(monotonic() - start, 2),
        "usage": {
            k: sum(c.get(k, 0) for c in model.calls)
            for k in ("input_tokens", "output_tokens", "cache_read_input_tokens")
        },
    }
    if score is None:
        row["acceptance_status"] = "unavailable"
    print(
        task.name, reason, row["requests"], "calls", score, row["elapsed"], flush=True
    )
    return row, patch


def calibrate_base(task: Case, image: str):
    """只对校准原版时的目标超时重试，不能用超时冒充已复现缺陷。"""
    attempts = []
    for _ in range(4):
        score = grade(task, {}, image)
        if score.get("invalid_tests"):
            raise ValueError("原版校准存在无效测试 " + task.name)
        slow = set(score.get("timed_out", ()))
        if not slow:
            return score, attempts
        attempts.append(score)
        if (
            not slow.issubset(task.fix)
            or score["missing"]
            or score["fixed"]
            or score["preserved"] != len(task.keep)
        ):
            break
    raise ValueError("原版校准超时 " + task.name)


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["calibrate", "run"])
    parser.add_argument("--data", required=True, type=Path)
    parser.add_argument(
        "--case", choices=list(ALL_CASES), dest="cases", action="append"
    )
    parser.add_argument("--image", default="python:3.12-slim-bookworm")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--group", choices=["auto", "solo"], default="auto")
    parser.add_argument("--max-calls", type=int)
    parser.add_argument("--task-calls", dest="stage_calls", type=int, default=24)
    parser.add_argument("--max-tokens", type=int, default=2304)
    parser.add_argument("--context-window", type=int, default=24576)
    parser.add_argument("--timeout", type=int, default=2400)
    parser.add_argument("--worker-rounds", type=int, default=2)
    parser.add_argument(
        "--allow-remote",
        action="store_true",
        help="显式允许通过指定 HTTPS 网关处理公开问题、源码片段及公开测试反馈，可能产生费用",
    )
    parser.add_argument(
        "--connect-retries",
        type=int,
        choices=(0, 1, 2),
        default=0,
        help="只重试建连失败，重试仍占用总预算",
    )
    return parser.parse_args(argv)


async def run(options):
    names = options.cases or list(CASES)
    if len(set(names)) != len(names):
        raise ValueError("不能重复任务")
    long = names[0] in LONG
    if any((name in LONG) != long for name in names) or (
        long and len({LONG[n].python for n in names}) != 1
    ):
        raise ValueError("每批任务必须使用同一测试环境和 Python 版本")
    image = resolve_image(options.image)
    out = options.output
    manifest = {
        "policy_version": "swe-verified-long-local-1"
        if long
        else "swe-verified-django-local-2",
        "cases": {n: asdict(ALL_CASES[n]) for n in names},
        "runtime_sha256": runtime_digest(),
        "image": image,
        "evaluator_sha256": hashlib.sha256(
            b"".join(
                p.read_bytes().replace(b"\r\n", b"\n")
                for p in sorted(Path(__file__).parent.glob("*.py"))
            )
        ).hexdigest(),
    }
    if options.action == "run":
        cfg = configuration(options, options.group)
        endpoint = endpoint_type(cfg.base_url)
        if urlsplit(cfg.base_url).username is not None:
            raise ValueError("模型端点不得内嵌凭证")
        if endpoint == "remote":
            manifest["policy_version"] = manifest["policy_version"].replace(
                "-local-", "-remote-"
            )
        manifest.update(endpoint_type=endpoint, connect_retries=options.connect_retries)
        if (
            options.max_calls < len(names) * options.stage_calls
            or options.context_window <= options.max_tokens
        ):
            raise ValueError("请明确设置能覆盖所选实例的预算和上下文")
        limits = Limits(options.max_calls, options.stage_calls)
        manifest.update(
            model=cfg.model,
            group=options.group,
            temperature=0,
            max_calls=options.max_calls,
            task_calls=options.stage_calls,
            worker_rounds=options.worker_rounds,
            timeout=options.timeout,
            max_tokens=options.max_tokens,
            context_window=options.context_window,
        )
    out.mkdir(parents=True, exist_ok=False)
    save(out / "manifest.json", manifest)
    rows = []
    for name in names:
        task = Case.load(options.data, name)
        if options.action == "calibrate":
            base, attempts = calibrate_base(task, image)
            solution = task.overlay("patch")
            reference = grade(task, solution, image)
            extra = {}
            if long:
                public = grade(task, {}, image, visible=True)["ok"]
            else:
                methods = public_methods(task, image)
                public = grade(task, {}, image, visible=True, methods=methods)["ok"]
                extra = {
                    "public_reference": grade(
                        task, solution, image, visible=True, methods=methods
                    )["ok"],
                    "public_method_count": len(methods),
                    "public_methods_sha256": hashlib.sha256(
                        encode(list(methods)).encode()
                    ).hexdigest(),
                }
            if (
                not public
                or not extra.get("public_reference", True)
                or base["fixed"]
                or base["missing"]
                or base["preserved"] != len(task.keep)
                or not reference["resolved"]
            ):
                raise ValueError("校准失败 " + name)
            rows.append(
                {
                    "case_id": name,
                    "base": base,
                    "reference": reference,
                    "public": public,
                    **extra,
                    **({"timeout_attempts": attempts} if attempts else {}),
                }
            )
            save(out / "calibration.json", rows)
            print(name, base["fail_to_pass"], base["pass_to_pass"], flush=True)
            continue
        row, patch = await solve(task, cfg, limits, image, options, out / name)
        rows.append(row)
        save(out / "results.json", rows)
        with (out / "predictions.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(
                encode(
                    {
                        "instance_id": name,
                        "model_name_or_path": cfg.model,
                        "model_patch": patch,
                    }
                )
                + "\n"
            )
        if row["accepted"] is None:
            return 2
    return 0 if options.action == "calibrate" or all(r["accepted"] for r in rows) else 1


def main():
    try:
        return asyncio.run(run(arguments()))
    except (
        OSError,
        ValueError,
        subprocess.SubprocessError,
        InfrastructureError,
    ) as exc:
        print("公开任务环境异常", type(exc).__name__, str(exc)[:180])
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
