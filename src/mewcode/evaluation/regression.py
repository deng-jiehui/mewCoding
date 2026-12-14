"""按固定提交运行 Agent，生成可导入评测控制台的归档。"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from mewcode.tools.process import IsolationError, command_sandbox_enabled, run_shell
from .artifacts import records


def _git(cwd: Path, *args: str, strip: bool = True) -> str:
    result = subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True,
    )
    output = os.fsdecode(result.stdout)
    return output.strip() if strip else output


def _run_agent(command: list[str], root: Path, artifact: Path, timeout: int) -> int | None:
    with (
        (artifact / "events.jsonl").open("w", encoding="utf-8") as events,
        (artifact / "stderr.txt").open("w", encoding="utf-8") as stderr,
        subprocess.Popen(
            command, cwd=root, stdout=events, stderr=stderr,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
        ) as process,
    ):
        try:
            return process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGINT)
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            return None


def _archive_diff(root: Path, artifact: Path, revision: str) -> list[str]:
    _git(root, "add", "--intent-to-add", "--", ".")
    flags = ["diff", "--no-ext-diff", "--no-textconv", "--no-renames", "HEAD"]
    names = _git(root, *flags, "--name-only", "-z", strip=False).split("\0")
    changed = [name for name in names if name]
    rows = [
        {"path": name, "diff": _git(root, "--literal-pathspecs", *flags, "--", name, strip=False),
         "baseline": revision}
        for name in changed
    ]
    (artifact / "diffs.json").write_text(json.dumps(rows, ensure_ascii=True), encoding="utf-8")
    (artifact / "diff.patch").write_bytes(os.fsencode(_git(root, *flags, "--binary", strip=False)))
    return changed


def _run_case(repo: Path, case: dict, config: Path, directory: Path, timeout: float) -> dict:
    revision = case["revision"]
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", revision):
        raise ValueError("revision 必须为完整 Git 提交 SHA")
    revision = _git(repo, "rev-parse", "--verify", f"{revision}^{{commit}}")
    artifact = directory / case["case_id"]
    artifact.mkdir()
    with TemporaryDirectory(prefix="mewcode-regression-") as temp:
        root = Path(temp) / "workspace"
        _git(Path(temp), "clone", "--quiet", "--no-local", "--no-checkout", str(repo), str(root))
        _git(root, "checkout", "--quiet", "--detach", revision)
        command = [
            sys.executable, "-I", "-m", "mewcode", "--config", str(config), "--prompt", case["prompt"],
        ]
        for tool in case.get("allow_tools", []):
            command.extend(("--allow-tool", tool))
        agent_exit_code = _run_agent(command, root, artifact, timeout)
        events = list(records(artifact / "events.jsonl"))
        reason = next((event.get("reason") for event in reversed(events) if event.get("kind") == "done"), "error")
        if agent_exit_code is None:
            reason = "timeout"
        elif agent_exit_code == 130 and reason in ("completed", "error"):
            reason = "cancelled"
        elif agent_exit_code != 0 and reason == "completed":
            reason = "error"
        completed = agent_exit_code == 0 and reason == "completed"
        execution_status = "error"
        if completed:
            execution_status = "completed"
        elif reason in ("timeout", "cancelled", "truncated", "max_iterations"):
            execution_status = "interrupted"
        checks = []
        for check in case["checks"]:
            try:
                output = asyncio.run(run_shell(
                    check, root, timeout, isolated=command_sandbox_enabled(),
                ))
                checks.append({"command": check, "passed": output.exit_code == 0,
                               "exit_code": output.exit_code, "output": (output.stdout + output.stderr)[-4000:]})
            except (IsolationError, OSError, TimeoutError) as error:
                checks.append({"command": check, "passed": False, "output": str(error) or "验证超时"})
        usage: dict[str, int] = {}
        for event in events:
            if event.get("kind") == "UsageOut":
                for name, value in (event["usage"] or {}).items():
                    if type(value) is int:
                        usage[name] = usage.get(name, 0) + value
        changed = _archive_diff(root, artifact, revision)
        checks_passed = all(result["passed"] for result in checks)
        return {
            "case_id": case["case_id"], "group": "mewcode", "artifact_path": artifact.name,
            "case_sha256": hashlib.sha256(json.dumps(case, sort_keys=True).encode()).hexdigest(),
            "revision": revision, "stop_reason": reason, "completed": completed,
            "execution_status": execution_status, "agent_exit_code": agent_exit_code,
            "accepted": completed and checks_passed, "checks_passed": checks_passed,
            "usage": usage, "score": {"checks": checks, "changed_files": changed},
        }


def main() -> int:
    parser = argparse.ArgumentParser(description="运行固定 Git 提交上的 MewCode 回归用例")
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--timeout", type=int, default=300)
    args = parser.parse_args()
    try:
        manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
        cases = manifest["cases"]
        ids = set()
        for case in cases:
            ident = case["case_id"]
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", ident) or ident in ids:
                raise ValueError("case_id 必须唯一并能用作目录名")
            if not isinstance(case["checks"], list) or not case["checks"]:
                raise ValueError("每个用例需要至少一个验收命令")
            ids.add(ident)
        if not ids or args.timeout < 1:
            raise ValueError("需要非空的用例清单和正数超时")
        config = args.config.resolve(strict=True)
        args.output.mkdir(parents=True)
        (args.output / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        results = [_run_case(args.repo.resolve(), case, config, args.output, args.timeout) for case in cases]
        (args.output / "results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
        return 0 if all(row["accepted"] for row in results) else 1
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as error:
        parser.exit(2, f"评测无法运行：{error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
