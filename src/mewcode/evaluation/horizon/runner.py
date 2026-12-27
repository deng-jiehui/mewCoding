"""让真实 AgentLoop 在单独仓库中连续交付。禁止加载用户笔记、脚本与外部工具。"""

from __future__ import annotations

import argparse
import asyncio
import difflib
import json
import re
import time
from contextlib import aclosing
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel

from mewcode.agent.events import AgentDone, AgentError, TextOut, ThinkOut
from mewcode.agent.loop import AgentLoop
from mewcode.config import CollaborationConfig, Config, load_config
from mewcode.conversation import Conversation
from mewcode.errors import ProviderError
from mewcode.evolution.adaptation import LearningTurn, LocalLearning
from mewcode.permission.engine import PermissionEngine, Verdict
from mewcode.permission.rules import Rule
from mewcode.providers.base import Done, normalize_system
from mewcode.providers.openai import OpenAIProvider
from mewcode.subagent.coordination import Collaboration
from mewcode.sysprompt import build_system
from mewcode.tools import Tool, ToolContext, ToolResult, default_registry
from mewcode.turn import TurnState

from .freeze import endpoint_type, evaluator_digest, runtime_digest
from .scoring import (
    InfrastructureError,
    calibrate,
    final_verdict,
    grade,
    resolve_image,
    snapshot,
)
from .suite import encode, select

POLICY = "horizon-3"


@dataclass
class Limits:
    total: int
    per_stage: int
    used: int = 0
    stage: int = 0
    blocked: bool = False

    def reserve(self):
        # 在第一个 await 前完成预占。主模型、规划器、调查者和复核共用同一计数器。
        if self.used >= self.total or self.stage >= self.per_stage:
            self.blocked = True
            raise ProviderError("本次评测请求预算已用完")
        self.stage += 1
        self.used += 1

    def new_stage(self):
        self.stage = 0
        self.blocked = False


def failure_kind(exc):
    text = str(exc)
    if text == "incomplete_stream":
        return text
    if "context" in text.lower() and (
        "exceed" in text.lower() or "too long" in text.lower()
    ):
        return "context_overflow"
    if "参数 JSON 解析失败" in text:
        return "invalid_tool"
    if match := re.match(r"HTTP (\d{3}):", text):
        return "http_" + match[1]
    if isinstance(exc.__cause__, httpx.HTTPError):
        return type(exc.__cause__).__name__
    return "upstream_error"


class Metered(OpenAIProvider):
    def __init__(self, config, client, limits, root, *, connect_retries=0):
        super().__init__(config, client)
        self.limits = limits
        self.root = root
        self.calls = []
        self.failures = 0
        self.connect_retries = connect_retries

    def _payload(self, messages, system, tools):
        body = super()._payload(messages, system, tools)
        body["max_tokens"] = self._cfg.max_tokens
        body["temperature"] = 0
        # 不外传本机临时目录名。不会把用户项目路径和系统配置拼入任务。
        for msg in body["messages"]:
            if isinstance(msg.get("content"), str):
                for value in (
                    str(self.root),
                    self.root.as_posix(),
                    str(self.root).replace("\\", "\\\\"),
                ):
                    msg["content"] = msg["content"].replace(value, ".")
        return body

    @property
    def remaining_requests(self):
        return min(
            self.limits.total - self.limits.used,
            self.limits.per_stage - self.limits.stage,
        )

    async def stream(self, messages, *, system=None, tools=None):
        names = {t.name for t in tools or []}
        reader = names or any(
            "只读调查" in block.text for block in normalize_system(system)
        )
        kind = "lead" if "write_file" in names else "reader" if reader else "planner"
        for attempt in range(self.connect_retries + 1):
            self.limits.reserve()
            call = {"kind": kind, "number": self.limits.used, "status": "interrupted"}
            self.calls.append(call)
            started = time.monotonic()
            received = False
            try:
                async with aclosing(
                    super().stream(messages, system=system, tools=tools)
                ) as stream:
                    async for event in stream:
                        received = True
                        if isinstance(event, Done):
                            call["status"] = event.stop_reason or "done"
                            for key in (
                                "input_tokens",
                                "output_tokens",
                                "cache_read_input_tokens",
                            ):
                                if type((event.usage or {}).get(key)) is int:
                                    call[key] = event.usage[key]
                        yield event
                if call["status"] == "interrupted":
                    raise ProviderError("incomplete_stream")
                return
            except ProviderError as exc:
                # 连接尚未建立才允许重新预占。读写中断、已收费的响应与 HTTP 错误均不重放。
                call["status"] = failure_kind(exc)
                if (
                    not received
                    and isinstance(
                        exc.__cause__, (httpx.ConnectError, httpx.ConnectTimeout)
                    )
                    and attempt < self.connect_retries
                    and self.remaining_requests
                ):
                    call["retried"] = True
                else:
                    if call["status"] not in {"context_overflow", "invalid_tool"}:
                        self.failures += 1
                    raise ProviderError(call["status"]) from None
            finally:
                call["seconds"] = round(time.monotonic() - started, 3)
            await asyncio.sleep(0.3 * (2**attempt))


async def _consume(response: httpx.Response):
    # 远端评测只记录最终事件。读完响应尾部，便于连接池安全复用 TLS 连接。
    await response.aread()


def model_client(config):
    remote = endpoint_type(config.base_url) == "remote"
    return httpx.AsyncClient(
        timeout=httpx.Timeout(
            config.request_timeout, connect=min(config.request_timeout, 12)
        ),
        trust_env=False,
        follow_redirects=False,
        limits=httpx.Limits(keepalive_expiry=90),
        event_hooks={"response": [_consume]} if remote else None,
    )


class CheckArgs(BaseModel):
    command: str


class VisibleChecks(Tool):
    name = "run_command"
    description = "只接受 command=check。在隔离容器运行所有已公开的回归和本轮示例。"
    params_model = CheckArgs
    sandbox_path_param = None

    def __init__(self, project, stage, image):
        self.project = project
        self.checks = project.checks(stage, public=True)
        self.image = image
        self.error = None
        self.cache = {}

    async def run(self, ctx, command):
        if command != "check":
            return ToolResult("仅支持 check", is_error=True)
        files = snapshot(ctx.cwd, self.project)
        key = encode(files)
        if key not in self.cache:
            try:
                self.cache[key] = await asyncio.to_thread(
                    grade, files, self.checks, self.image
                )
            except InfrastructureError as exc:
                self.error = str(exc)
                return ToolResult("公开检查环境不可用", is_error=True)
        checks = self.cache[key]
        errors = [r["name"] + " " + r["detail"] for r in checks if not r["passed"]]
        summary = f"公开验收通过 {len(checks) - len(errors)}/{len(checks)}"
        return ToolResult(
            "\n".join([summary, *errors[:4]]),
            is_error=bool(errors),
            exit_code=int(bool(errors)),
            executed=True,
        )


def permissions(root, project):
    class Policy(PermissionEngine):
        async def decide(self, tool, arguments, ask, *, cwd=None):
            name = tool.name
            path = (
                str(arguments.get("path") or ".").replace("\\", "/").removeprefix("./")
            )
            if (
                name in {"read_file", "edit_file", "write_file"}
                and path not in project.files
            ):
                return Verdict("deny", "只能使用任务列出的源文件")
            if name in {"search_code", "find_files"} and path not in {
                ".",
                "",
                *project.files,
            }:
                return Verdict("deny", "只能查本项目")
            if name == "run_command" and arguments.get("command") != "check":
                return Verdict("deny", "命令只允许 check")
            return await super().decide(tool, arguments, ask, cwd=cwd)

    policy = Policy(root, mode="strict")
    for name in (
        "read_file",
        "write_file",
        "edit_file",
        "search_code",
        "find_files",
        "update_plan",
        "run_command",
    ):
        policy.rules.add_session(Rule("allow", name, "*", "session"))
    return policy


def save(path, value):
    part = path.with_suffix(".pending")
    part.write_text(
        json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    part.replace(path)


def changes(project, files):
    return [
        {
            "path": path,
            "baseline": project.fingerprint,
            "diff": "".join(
                difflib.unified_diff(
                    original.splitlines(True),
                    files[path].splitlines(True),
                    "a/" + path,
                    "b/" + path,
                )
            ),
        }
        for path, original in project.files.items()
        if files[path] != original
    ]


async def run_stage(project, index, work, mem, config, model, image, artifact, timeout):
    model.limits.new_stage()
    start = len(model.calls)
    failed = model.failures
    t = time.monotonic()
    registry = default_registry()
    registry.unregister("run_command")
    checker = VisibleChecks(project, index, image)
    registry.register(checker)
    turn = TurnState()
    ctx = ToolContext(work, permission=permissions(work, project), turn=turn)
    prompt = project.prompt(index)
    conv = Conversation()
    conv.add("user", prompt)
    loop = AgentLoop(
        model,
        registry,
        ctx,
        max_iterations=config.max_iterations,
        collaboration=Collaboration(config, prompt),
        learning=LearningTurn(mem, prompt) if config.adaptive_learning else None,
        verification_commands=("check",),
        verification_trusted=True,
    )
    system = build_system(
        config,
        env="仓库根目录为 .，所有路径均为相对路径。Python 3.12。唯一可执行的命令是 check。",
    )
    reason = "error"
    output = []
    with (artifact / "events.jsonl").open("a", encoding="utf-8") as log:
        try:
            async with asyncio.timeout(timeout) as deadline:
                async for event in loop.run(
                    conv, system=system, tools=registry.specs()
                ):
                    if isinstance(event, ThinkOut):
                        continue
                    if isinstance(event, TextOut):
                        output.append(event.text)
                        continue
                    if isinstance(event, AgentDone):
                        reason = event.reason
                    if isinstance(event, AgentError):
                        reason = "error"
                    log.write(
                        encode(
                            {
                                "stage": index,
                                "kind": "done"
                                if isinstance(event, AgentDone)
                                else type(event).__name__,
                                **asdict(event),
                            }
                        )
                        + "\n"
                    )
                    log.flush()
            if deadline.expired():
                reason = "timeout"
        except TimeoutError:
            reason = "timeout"
        finally:
            await ctx.session.aclose()
    calls = model.calls[start:]
    if model.limits.blocked and reason == "error":
        reason = "budget"
    if checker.error or model.failures > failed:
        reason = "unavailable"
    files = snapshot(work, project)
    save(artifact / f"files-{index}.json", files)
    checks = None
    if reason != "unavailable":
        try:
            checks = await asyncio.to_thread(grade, files, project.checks(index), image)
        except InfrastructureError:
            reason = "unavailable"
    result = {
        "stage": index,
        "reason": reason,
        "calls": calls,
        "answer": "".join(output),
        "coordination": turn.coordination.model_dump(mode="json"),
        "budget_exhausted": model.limits.blocked,
        "checks": checks,
        "elapsed": round(time.monotonic() - t, 2),
        "changed": [d["path"] for d in changes(project, files)],
    }
    save(artifact / f"stage-{index}.json", result)
    print(
        project.name,
        index,
        reason,
        f"{len(calls)} calls",
        f"{sum(c['passed'] for c in checks)}/{len(checks)}"
        if checks
        else "unavailable",
        result["elapsed"],
        flush=True,
    )
    return result


async def trial(
    project, group, config, limits, directory, image, timeout, connect_retries=0
):
    artifact = directory / f"{project.name}-{group}"
    artifact.mkdir()
    stages = []
    with TemporaryDirectory(prefix="mew-exp-") as tmp:
        work = Path(tmp) / "repo"
        work.mkdir()
        for name, content in project.files.items():
            (work / name).write_text(content, "utf-8")
        mem = LocalLearning(Path(tmp) / "profile", work)
        async with model_client(config) as client:
            model = Metered(
                config, client, limits, work, connect_retries=connect_retries
            )
            for idx in range(1, 4):
                result = await run_stage(
                    project, idx, work, mem, config, model, image, artifact, timeout
                )
                stages.append(result)
                if result["reason"] == "unavailable":
                    break
        diff = changes(project, snapshot(work, project))
        save(artifact / "diffs.json", diff)
        (artifact / "diff.patch").write_text("".join(d["diff"] for d in diff), "utf-8")
        save(artifact / "learning.json", json.loads(mem.control("show")))
    reasons = [s["reason"] for s in stages]
    checks = stages[-1]["checks"]
    usage = {
        key: sum(c.get(key, 0) for c in model.calls)
        for key in ("input_tokens", "output_tokens", "cache_read_input_tokens")
    }
    return {
        "case_id": project.name,
        "group": group,
        "artifact_path": artifact.name,
        "case_sha256": project.fingerprint,
        "stop_reason": reasons[-1],
        "reasons": reasons,
        "requests": len(model.calls),
        "usage": usage,
        "elapsed": round(sum(s["elapsed"] for s in stages), 2),
        **final_verdict(stages),
        "score": {"checks": checks or [], "changed_files": [d["path"] for d in diff]},
        "stages": [{k: v for k, v in s.items() if k != "answer"} for s in stages],
    }


def arguments(argv=None):
    parser = argparse.ArgumentParser(
        description="三轮代码交付评测，固定镜像和验收，不加载用户工作区。"
    )
    parser.add_argument("action", choices=["calibrate", "run"])
    parser.add_argument(
        "--split", choices=["dev", "holdout", "transfer"], default="dev"
    )
    parser.add_argument("--case", dest="cases", action="append")
    parser.add_argument("--image", default="python:3.12-slim-bookworm")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--group", choices=["solo", "auto"], default="auto")
    parser.add_argument("--config", type=Path)
    parser.add_argument(
        "--allow-remote",
        action="store_true",
        help="明确允许使用指定配置中的 HTTPS 模型，可能计费",
    )
    parser.add_argument("--max-calls", type=int)
    parser.add_argument("--stage-calls", type=int, default=12)
    parser.add_argument("--max-tokens", type=int, default=3000)
    parser.add_argument("--timeout", type=int, default=900)
    parser.add_argument("--worker-rounds", type=int, default=1)
    parser.add_argument(
        "--connect-retries",
        type=int,
        choices=range(3),
        default=0,
        help="只重试建连失败，重试也消耗预算",
    )
    return parser.parse_args(argv)


def configuration(args, group):
    if args.config is None:
        raise ValueError("必须显式指定模型配置")
    src = load_config(args.config)
    loc = urlsplit(src.base_url)
    local = endpoint_type(src.base_url) == "local"
    if (
        src.protocol != "openai"
        or not loc.hostname
        or loc.username
        or loc.fragment
        or loc.query
    ):
        raise ValueError("须使用无内嵌凭证的 OpenAI 兼容端点")
    if not local and not (args.allow_remote and loc.scheme == "https"):
        raise ValueError("默认只允许本机推理。外部模型需要 HTTPS 和 --allow-remote")
    if not (
        0 < args.stage_calls <= 80
        and args.max_calls
        and args.max_calls > 0
        and 32 <= args.max_tokens <= 32000
        and 1 <= args.timeout <= 86400
    ):
        raise ValueError("请设置有效的 --max-calls、单阶段预算和超时")
    return Config(
        protocol="openai",
        model=src.model,
        base_url=src.base_url,
        api_key=src.api_key,
        max_tokens=args.max_tokens,
        max_iterations=args.stage_calls,
        request_timeout=min(args.timeout, 300),
        session_persist=False,
        adaptive_learning=group != "solo",
        collaboration=CollaborationConfig(
            mode="off" if group == "solo" else "auto",
            workers=2,
            max_rounds=args.worker_rounds,
            timeout_seconds=min(240, args.timeout),
        ),
    )


async def run(args):
    projects = select(args.split, args.cases)
    image = resolve_image(args.image)
    if args.action == "run":
        cfg = configuration(args, args.group)
        if args.max_calls < 3 * len(projects) * args.stage_calls:
            raise ValueError("总请求预算不足以覆盖全部任务，请减少任务或每阶段预算")
    out = args.output
    out.mkdir(parents=True, exist_ok=False)
    manifest = {
        "policy_version": POLICY,
        "evaluator_sha256": evaluator_digest(),
        "runtime_sha256": runtime_digest(),
        "split": args.split,
        "image": image,
        "cases": {p.name: p.fingerprint for p in projects},
    }
    if args.action == "calibrate":
        rows = []
        for project in projects:
            row = await asyncio.to_thread(calibrate, project, image)
            rows.append(row)
            print(encode(row), flush=True)
        save(out / "calibration.json", rows)
        save(out / "manifest.json", manifest)
        return 0
    manifest.update(
        {
            "group": args.group,
            "model": cfg.model,
            "endpoint_type": endpoint_type(cfg.base_url),
            "max_calls": args.max_calls,
            "stage_calls": args.stage_calls,
            "timeout": args.timeout,
            "max_tokens": args.max_tokens,
            "worker_rounds": args.worker_rounds,
            "connect_retries": args.connect_retries,
            "temperature": 0,
        }
    )
    save(out / "manifest.json", manifest)
    limits = Limits(args.max_calls, args.stage_calls)
    results = []
    for project in projects:
        row = await trial(
            project,
            args.group,
            cfg,
            limits,
            out,
            image,
            args.timeout,
            args.connect_retries,
        )
        results.append(row)
        save(out / "results.json", results)
        if row["accepted"] is None:
            return 2
    return 0 if all(r["accepted"] for r in results) else 1


def main():
    args = arguments()
    try:
        return asyncio.run(run(args))
    except (OSError, ValueError, InfrastructureError) as exc:
        print("评测启动失败", type(exc).__name__, str(exc)[:250])
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
