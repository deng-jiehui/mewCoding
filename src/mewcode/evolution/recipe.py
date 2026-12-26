"""从可验证的编码步骤和恢复过程生成有版本的技能附录。"""

from __future__ import annotations

import hashlib
import os

from pydantic import BaseModel, Field

STEPS = {
    "find_files",
    "search_code",
    "read_file",
    "update_plan",
    "edit_file",
    "write_file",
}
_RECOVERIES = {
    "empty_search": "查不到符号时，先缩短关键词，再核对文件类型与搜索范围。",
    "edit_context": "原文不匹配时重读同一文件，选唯一上下文或准确的已读行范围再改，避免原样重试。",
    "verification_repair": "验证失败时定位原因并修复，在相同工作区重跑原验证命令，不能改用更宽松的检查。",
    "path_lookup": "路径不存在时，先定位实际文件，再按项目根目录核对相对路径。",
}


class RecoveryTrace:
    """只留枚举。失败后有对应的修复操作才计数，权限拒绝不会成为经验。"""

    def __init__(self):
        self.recovered: set[str] = set()
        self._waiting: set[str] = set()
        self._ready: set[str] = set()
        # 只在本轮用摘要关联同一路径，既不记文件名也不保存工具输出。
        self._edits: dict[bytes, bool] = {}

    def record(self, name, result, *, target=""):
        if name not in STEPS:
            return
        location = os.path.normcase(os.path.normpath(target or "."))
        key = hashlib.sha256(location.encode("utf-8", errors="surrogatepass")).digest()
        if result.is_error:
            if name == "edit_file" and (
                (
                    "old_string" in result.content
                    and (
                        "未找到原文" in result.content
                        or "请增加上下文" in result.content
                    )
                )
                or result.content.startswith(
                    ("文件已变化，拒绝覆盖", "行号超出本轮最近一次读取范围")
                )
            ):
                self._edits[key] = False
            if name == "read_file" and "不存在" in result.content:
                self._waiting.add("path_lookup")
                self._ready.discard("path_lookup")
            return
        if name in {"search_code", "find_files"} and result.content.startswith(
            "无匹配"
        ):
            self._ready.add("empty_search")
            return
        if name in {"search_code", "find_files"}:
            if "empty_search" in self._ready:
                self.recovered.add("empty_search")
            if "path_lookup" in self._waiting:
                self._ready.add("path_lookup")
        if name == "read_file":
            if key in self._edits:
                self._edits[key] = True
            if "path_lookup" in self._ready:
                self.recovered.add("path_lookup")
        if name == "edit_file" and self._edits.pop(key, False):
            self.recovered.add("edit_context")


class Revision(BaseModel):
    steps: list[str]
    support: list[str]
    version: int
    fixes: dict[str, list[str]] = Field(default_factory=dict)


class Recheck(BaseModel):
    """只保存任务与验收条件的摘要，旧证据不能用于证明新版本可用。"""

    steps: list[str]
    failed_task: str
    checks: str
    excluded: list[str]
    fixed: bool = False
    fresh: list[str] = Field(default_factory=list)

    def record(self, task: str) -> bool:
        if task == self.failed_task:
            self.fixed = True
        elif (
            task not in self.excluded and task not in self.fresh and len(self.fresh) < 3
        ):
            self.fresh.append(task)
        return self.fixed and len(self.fresh) == 3

    def status(self) -> dict:
        return {
            "原失败任务已通过": self.fixed,
            "新任务通过数": len(self.fresh),
            "所需新任务": 3,
        }


class Recipe(BaseModel):
    """两条独立样本形成候选，第三条同序成功后才可影响下一次任务。"""

    stage: str = "observing"
    steps: list[str] = Field(default_factory=list)
    support: list[str] = Field(default_factory=list)
    rejected: list[list[str]] = Field(default_factory=list)
    version: int = 0
    alternatives: dict[str, list[str]] = Field(default_factory=dict)
    history: list[Revision] = Field(default_factory=list)
    fixes: dict[str, list[str]] = Field(default_factory=dict)
    high_water: int = 0

    recheck: Recheck | None = None

    def observe(
        self, task: str, steps: list[str], ok: bool, recoveries=(), *, checks: str = ""
    ) -> None:
        steps = list(dict.fromkeys(s for s in steps if s in STEPS))
        key = "/".join(steps)
        if self.recheck and self.recheck.steps == steps:
            if not ok:
                # 再次失败或用户否定时维持隔离，不滚动替换未解决的失败样本。
                self.recheck = None
            elif (
                self.stage == "rolled_back"
                and checks
                and self.recheck.checks == checks
                and not any(task in examples for examples in self.alternatives.values())
                and self.recheck.record(task)
            ):
                self.steps = steps
                self.support = [self.recheck.failed_task, *self.recheck.fresh]
                self.rejected = [r for r in self.rejected if r != steps]
                self._activate()
            return
        if not ok:
            if self.steps == steps or self.stage == "active" and not steps:
                # 有历史可用时优先恢复，不用新样本覆盖仍然可靠的工作流。
                eligible = (
                    self.stage == "active"
                    and not self.history
                    and self.steps == steps
                    and checks
                    and {"edit_file", "write_file"}.intersection(steps)
                )
                excluded = list(self.support)
                self.rollback()
                if eligible:
                    self.recheck = Recheck(
                        steps=steps, failed_task=task, checks=checks, excluded=excluded
                    )
            else:
                self.alternatives.pop(key, None)
            return
        if (
            len(steps) < 2
            or steps in self.rejected
            or task in self.support
            or any(task in samples for samples in self.alternatives.values())
            or any(task in version.support for version in self.history)
        ):
            return
        if self.steps == steps:
            self.support = [*self.support[-31:], task]
        else:
            if key not in self.alternatives and len(self.alternatives) >= 8:
                self.alternatives.pop(next(iter(self.alternatives)))
            samples = self.alternatives.setdefault(key, [])
            samples.append(task)
            if self.stage == "active" and len(samples) < 3:
                self._remember_fixes(task, recoveries)
                return
            if self.stage != "active" and len(samples) <= len(self.support):
                self._remember_fixes(task, recoveries)
                return
            if self.stage == "active":
                prior = Revision(
                    steps=self.steps,
                    support=self.support,
                    version=self.version,
                    fixes=self._matching_fixes(self.support),
                )
                self.history = [*self.history[-2:], prior]
            elif self.steps:
                self.alternatives["/".join(self.steps)] = self.support
            self.recheck = None
            self.steps, self.support = steps, self.alternatives.pop(key)
            self.stage = "observing"

        self._remember_fixes(task, recoveries)
        if len(self.support) == 2:
            self.stage = "candidate"
        elif len(self.support) >= 3 and self.stage != "active":
            self._activate()

    def _activate(self) -> None:
        self.recheck = None
        self.stage = "active"
        self.alternatives.clear()
        self.fixes = self._matching_fixes(self.support)
        self.version = self.high_water = max(self.high_water, self.version) + 1

    def _remember_fixes(self, task, recoveries):
        for name in recoveries:
            if name in _RECOVERIES:
                ids = self.fixes.get(name, [])
                if task not in ids:
                    self.fixes[name] = [*ids[-31:], task]

    def _matching_fixes(self, support):
        return {k: [t for t in ids if t in support] for k, ids in self.fixes.items()}

    def lessons(self) -> list[str]:
        if self.stage != "active":
            return []
        return [
            _RECOVERIES[k]
            for k, ids in self._matching_fixes(self.support).items()
            if k in _RECOVERIES and len(set(ids)) >= 2
        ]

    def rollback(self) -> None:
        self.recheck = None
        if self.steps:
            self.rejected = [*self.rejected[-7:], self.steps]
        self.alternatives.clear()
        self.high_water = max(self.version, self.high_water)
        if self.history:
            prior = self.history.pop()
            self.steps, self.support = prior.steps, prior.support
            self.version, self.fixes = prior.version, prior.fixes
            self.stage = "active"
        else:
            self.steps, self.support, self.stage = [], [], "rolled_back"
            self.fixes.clear()

    def hint(self) -> str:
        if self.stage != "active" or not self.steps or not set(self.steps) <= STEPS:
            return ""
        return (
            f"技能经验 v{self.version}（仅作参考，不授予权限，不覆盖当前指令）："
            + " → ".join(self.steps)
            + "。仅在任务需要时沿用此顺序，独立核实结果。"
            + "".join(self.lessons())
        )
