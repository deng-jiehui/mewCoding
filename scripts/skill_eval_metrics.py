"""评测侧工具与首次修改指标；不把隐藏判定反馈给 Agent。"""

from pathlib import Path
import shutil
from time import perf_counter

from scripts.skill_eval_cases import (
    score_repair, scope_result, workspace_files, write_json,
)


class TaskMetrics:
    """沿原工具观察入口记录事实，不介入工具选择或执行结果。"""

    def __init__(self, workspace, case, initial, output):
        self.workspace = workspace
        self.case = case
        self.initial = initial
        self.output = Path(output)
        self.files = initial["files"]
        self.attempts = []
        self.modifications = []
        self.first_candidate = None
        self.judging_seconds = 0.0
        self.errors = []
        self.commands = set()
        self.repeated_commands = 0

    def observe(self, phase, execution):
        if phase != "finish":
            return
        try:
            self._finish(execution)
        except Exception as exc:
            # 原观察入口会隔离异常，因此显式留档，避免静默漏记为零。
            self.errors.append(f"{type(exc).__name__}: {exc}")

    def _finish(self, execution):
        result = execution.result
        self.attempts.append({
            "name": execution.name, "call_id": execution.call_id,
            "started": execution.started, "cancelled": execution.cancelled,
            "is_error": result.is_error if result else None,
            "exit_code": result.exit_code if result else None,
        })
        if execution.started and execution.name == "run_command":
            key = (execution.arguments.get("command"),
                   tuple(sorted(self.files.items())))
            self.repeated_commands += int(key in self.commands)
            self.commands.add(key)
        current = workspace_files(self.workspace, case=self.case)
        changed = sorted(name for name in self.files.keys() | current.keys()
                         if self.files.get(name) != current.get(name))
        self.files = current
        if not changed:
            return
        self.modifications.append({"tool": execution.name,
                                   "call_id": execution.call_id,
                                   "changed_files": changed})
        if (self.case.skill != "regression-fix"
                or self.first_candidate is not None):
            return
        started = perf_counter()
        try:
            archive = self.output / "first-candidate"
            archive.mkdir(exist_ok=False)
            for name in current:
                destination = archive / name
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(self.workspace / name, destination)
            score = score_repair(archive, self.case)
            scope = scope_result(self.workspace, self.initial, self.case)
            self.first_candidate = {
                "after_tool": execution.name, "call_id": execution.call_id,
                "files": current, "score": score,
                "scope_passed": scope["scope_passed"],
                "out_of_scope": scope["out_of_scope"],
                "passed": bool(score["behavior_passed"]
                               and scope["scope_passed"]),
                "metric": "initial_edit_snapshot",
                "repair_attempt_boundary": False,
                "definition": "首个实际工具操作后的编辑快照，不代表一次完整修复",
            }
            write_json(self.output / "first-candidate.json",
                       self.first_candidate)
        finally:
            self.judging_seconds += perf_counter() - started

    def result(self):
        return {
            "tool_calls": len(self.attempts),
            "invalid_tool_calls": sum(not row["started"] and row["is_error"]
                                      is True for row in self.attempts),
            "tool_errors": sum(row["is_error"] is True
                               for row in self.attempts),
            "repeated_unchanged_commands": self.repeated_commands,
            "modification_events": len(self.modifications),
            "modified_files": sorted({name for row in self.modifications
                                      for name in row["changed_files"]}),
            "diagnostic_scope_passed": not self.modifications,
            "candidate_judging_seconds": self.judging_seconds,
            "first_candidate": self.first_candidate,
            "initial_edit_snapshot": self.first_candidate,
            "metric_notes": {
                "first_candidate": "兼容旧字段，语义为首个编辑快照；不统计首次修复成功率",
            },
            "attempts": self.attempts, "modifications": self.modifications,
            "errors": self.errors,
        }
