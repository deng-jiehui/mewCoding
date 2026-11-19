"""真实仓库装配、Linux 命令与隔离的官方评分子进程。"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path
from uuid import uuid4

from mewcode.tools.base import ToolContext, ToolResult
from mewcode.tools.command import RunCommandTool

from .swebench import official_score, write_json


def docker(*args, timeout=120, check=True):
    result = subprocess.run(
        ["docker", *map(str, args)], capture_output=True, timeout=timeout,
    )
    if check and result.returncode:
        raise RuntimeError(result.stderr.decode("utf-8", errors="replace"))
    return result


def git(workspace: Path, *args) -> str:
    result = subprocess.run(
        ["git", "-c", "core.autocrlf=false", "-c", "core.fileMode=false",
         "-c", f"safe.directory={workspace.resolve().as_posix()}",
         "-C", str(workspace), *args], capture_output=True, timeout=60,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.decode("utf-8", errors="replace"))
    return result.stdout.decode("utf-8", errors="replace")


class ContainerCommandTool(RunCommandTool):
    description = (
        "在 Linux 测试容器的 /testbed 执行 bash 命令，已激活项目 testbed 环境。"
        "返回真实退出码、stdout 和 stderr。文件工具使用宿主工作目录中的相同仓库。"
    )

    def __init__(self, container: str):
        self.container = container

    async def run(self, ctx: ToolContext, command: str, timeout: int = 60):
        seconds = max(1, min(timeout or 60, 600))
        proc = await asyncio.create_subprocess_exec(
            "docker", "exec", "-w", "/testbed", self.container,
            "timeout", "--signal=KILL", str(seconds), "bash", "-lc",
            "source /opt/miniconda3/bin/activate && conda activate testbed && "
            "git config --global --add safe.directory /testbed && " + command,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), seconds + 10)
        except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
            # 中断后停止本次专属容器，不能让后台命令继续写仓库。
            stop = await asyncio.create_subprocess_exec(
                "docker", "stop", "-t", "1", self.container,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await stop.wait()
            proc.kill()
            await proc.wait()
            if isinstance(exc, asyncio.CancelledError):
                raise
            return ToolResult("容器命令超时，已停止本次容器", is_error=True)
        parts = [f"exit code: {proc.returncode}"]
        if out:
            parts.append("stdout:\n" + out.decode("utf-8", errors="replace"))
        if err:
            parts.append("stderr:\n" + err.decode("utf-8", errors="replace"))
        return ToolResult("\n".join(parts), exit_code=proc.returncode)


class RepositoryMetrics:
    """只统计已执行操作；不对每次编辑运行隐藏测试。"""

    judging_seconds = 0.0

    def __init__(self, workspace):
        self.workspace = workspace
        self.attempts = []

    def observe(self, phase, execution):
        if phase == "finish":
            self.attempts.append({
                "started": execution.started,
                "error": execution.result.is_error if execution.result else None,
            })

    def result(self):
        return {
            "tool_calls": len(self.attempts),
            "invalid_tool_calls": sum(not x["started"] and x["error"] is True
                                      for x in self.attempts),
            "tool_errors": sum(x["error"] is True for x in self.attempts),
            "errors": [], "first_candidate": None,
        }


class SWEbenchWorkspace:
    def __init__(self, directory: Path, case, grading_path: Path):
        self.directory = directory
        self.workspace = directory / "workspace"
        self.case = case
        self.grading_path = grading_path
        self.container = "mew-swe-" + uuid4().hex[:16]

    def prepare(self):
        image = self.case.judge["image"]["image_id"]
        # 只接受已装配的固定镜像，不在模型运行中静默拉取 latest。
        docker("image", "inspect", image)
        source = "mew-swe-source-" + uuid4().hex[:16]
        docker("create", "--name", source, image)
        try:
            self.workspace.mkdir(parents=True, exist_ok=False)
            docker("cp", source + ":/testbed/.", self.workspace, timeout=180)
        finally:
            docker("rm", "-f", source, check=False)
        base = self.case.judge["base_commit"]
        git(self.workspace, "reset", "--hard", base)
        if git(self.workspace, "rev-parse", "HEAD").strip() != base:
            raise RuntimeError("仓库基线与题目不一致")
        docker(
            "run", "-d", "--name", self.container,
            "--label", "mewcode.evaluation=swebench", "--cpus", "2",
            "--memory", "4g", "--mount",
            f"type=bind,source={self.workspace.resolve()},target=/testbed",
            "-w", "/testbed", image, "tail", "-f", "/dev/null",
        )
        write_json(self.directory / "environment.json", {
            **self.case.judge, "container": self.container,
            "host_workspace": str(self.workspace.resolve()),
            "command_workspace": "/testbed", "command_platform": "Linux",
        })
        return {"commit": base, "files": {}}

    def configure(self, registry):
        registry.register(ContainerCommandTool(self.container))

    def environment(self, config):
        return (
            "# 环境\n"
            f"文件工具工作目录: {self.workspace.resolve()}\n"
            "命令执行平台: Linux x86_64；shell: bash\n"
            "run_command 工作目录: /testbed；与文件工具操作同一份仓库。\n"
            "命令已激活 testbed 项目环境；命令内请使用 Linux 路径。\n"
            f"仓库: {self.case.judge['repo']}\n"
            f"基线提交: {self.case.judge['base_commit']}\n"
            f"后端: {config.protocol} · {config.model}"
        )

    def scope(self):
        git(self.workspace, "add", "-N", "--", ".", ":!.mewcode")
        changed = git(self.workspace, "diff", "--name-only", "HEAD", "--",
                      ".", ":!.mewcode").splitlines()
        return {"changed_files": changed, "out_of_scope": [],
                "scope_passed": True, "final_files": {}}

    def score(self):
        self.close()
        self.scope()
        patch = git(self.workspace, "diff", "--binary", "HEAD", "--",
                    ".", ":!.mewcode")
        path = self.directory / "model.patch"
        path.write_text(patch, encoding="utf-8", newline="\n")
        return grade_patch(self.grading_path, path, self.directory / "official",
                           self.case.judge["image"]["image_id"],
                           harness_image=self.case.judge["image"]["harness_image_id"])

    def close(self):
        docker("rm", "-f", self.container, check=False)


def grade_patch(grading_path: Path, patch: Path, output: Path, image_id: str,
                *, harness_image: str, timeout=900):
    """官方评分在专属 Linux 容器运行，隐藏资产不挂载到 Agent 容器。"""
    output.mkdir(parents=True, exist_ok=False)
    shutil.copyfile(patch, output / "model.patch")
    script = Path(__file__).resolve().parents[3] / "scripts/swebench_grade.py"
    container = "mew-swe-grade-" + uuid4().hex[:16]
    command = [
        "docker", "run", "--rm", "--name", container,
        "--label", "mewcode.evaluation=swebench-grader", "--cpus", "2",
        "--memory", "4g", "-v", "/var/run/docker.sock:/var/run/docker.sock",
        "--mount", f"type=bind,source={output.resolve()},target=/output",
        "--mount", f"type=bind,source={grading_path.resolve()},"
        "target=/grading-instance.json,readonly",
        "--mount", f"type=bind,source={script.resolve()},"
        "target=/swebench_grade.py,readonly",
        harness_image, "/opt/miniconda3/bin/python", "-X", "utf8",
        "/swebench_grade.py", "--instance", "/grading-instance.json",
        "--patch", "/output/model.patch", "--image", image_id,
        "--output", "/output", "--timeout", str(timeout),
    ]
    write_json(output / "controller.json", {
        "container": container, "harness_image_id": harness_image,
        "task_image_id": image_id, "platform": "Linux", "command": command,
    })
    with (output / "harness.log").open("w", encoding="utf-8") as stream:
        try:
            result = subprocess.run(
                command, stdout=stream, stderr=subprocess.STDOUT,
                timeout=timeout + 120, check=False,
            )
            report_path = output / "report.json"
            report = json.loads(report_path.read_text(encoding="utf-8")) \
                if report_path.is_file() else {}
            instance = json.loads(grading_path.read_text(encoding="utf-8"))
            score = official_score(report, instance["instance_id"])
            if result.returncode:
                score.update(behavior_passed=None, judge_error="官方评分进程失败")
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            docker("rm", "-f", container, check=False)
            score = {"behavior_passed": None, "checks": [],
                     "judge_error": f"{type(exc).__name__}: {exc}"}
    write_json(output / "score.json", score)
    return score
