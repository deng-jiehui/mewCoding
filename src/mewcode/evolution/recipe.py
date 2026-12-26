"""从可验证的编码步骤和恢复过程生成有版本的技能附录。"""

from __future__ import annotations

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
    "edit_context": "编辑前重读目标文件，选取唯一上下文并核对空白，匹配失败就停止替换。",
    "path_lookup": "路径不存在时，先定位实际文件，再按项目根目录核对相对路径。",
}


class RecoveryTrace:
    """只留枚举。失败后有对应的修复操作才计数，权限拒绝不会成为经验。"""

    def __init__(self):
        self.recovered: set[str] = set()
        self._waiting: set[str] = set()
        self._ready: set[str] = set()

    def record(self, name, result):
        if name not in STEPS:
            return
        if result.is_error:
            if (
                name == "edit_file"
                and "old_string" in result.content
                and ("未找到原文" in result.content or "请增加上下文" in result.content)
            ):
                self._waiting.add("edit_context")
                self._ready.discard("edit_context")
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
            if "edit_context" in self._waiting:
                self._ready.add("edit_context")
            if "path_lookup" in self._ready:
                self.recovered.add("path_lookup")
        if name == "edit_file" and "edit_context" in self._ready:
            self.recovered.add("edit_context")


class Revision(BaseModel):
    steps: list[str]
    support: list[str]
    version: int
    fixes: dict[str, list[str]] = Field(default_factory=dict)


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

    def observe(self, task: str, steps: list[str], ok: bool, recoveries=()) -> None:
        steps = list(dict.fromkeys(s for s in steps if s in STEPS))
        key = "/".join(steps)
        if not ok:
            if self.steps == steps or self.stage == "active" and not steps:
                self.rollback()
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
            self.steps, self.support = steps, self.alternatives.pop(key)
            self.stage = "observing"

        self._remember_fixes(task, recoveries)
        if len(self.support) == 2:
            self.stage = "candidate"
        elif len(self.support) >= 3 and self.stage != "active":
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
