"""本地增量学习。只记录偏好枚举、任务摘要哈希和安全工具名，不改写技能源文件。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from pydantic import BaseModel, Field

from mewcode.evolution.preferences import (
    Preferences,
    preference_signal,
    private,
    scenario,
)

_STEPS = {
    "find_files",
    "search_code",
    "read_file",
    "update_plan",
    "edit_file",
    "write_file",
}


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:24]


class Recipe(BaseModel):
    """相同操作顺序在两个任务出现后成为候选，第三个不同任务离线匹配后才启用。"""

    stage: str = "observing"
    steps: list[str] = Field(default_factory=list)
    support: list[str] = Field(default_factory=list)
    rejected: list[list[str]] = Field(default_factory=list)
    version: int = 0
    alternatives: dict[str, list[str]] = Field(default_factory=dict)

    def observe(self, task: str, steps: list[str], ok: bool) -> None:
        steps = list(dict.fromkeys(s for s in steps if s in _STEPS))
        if not ok:
            if self.stage in {"candidate", "active"} or self.steps == steps:
                self.rollback()
            return
        if task in self.support or len(steps) < 2 or steps in self.rejected:
            return
        if self.steps != steps:
            if self.stage == "active":
                return
            # 交替遇到多种工作方式时分别累计，避免最先出现的候选一直占位。
            signature = "/".join(steps)
            if any(task in samples for samples in self.alternatives.values()):
                return
            if signature not in self.alternatives and len(self.alternatives) >= 8:
                self.alternatives.pop(next(iter(self.alternatives)))
            samples = self.alternatives.setdefault(signature, [])
            samples.append(task)
            if len(samples) <= len(self.support):
                return
            if self.steps:
                self.alternatives["/".join(self.steps)] = self.support
            self.steps, self.support = steps, self.alternatives.pop(signature)
            self.stage = "observing"
        else:
            self.support = [*self.support[-31:], task]
        if len(self.support) == 2:
            self.stage = "candidate"
        elif len(self.support) >= 3 and self.stage != "active":
            self.stage = "active"
            self.alternatives.clear()
            self.version += 1

    def rollback(self) -> None:
        if self.steps:
            self.rejected = [*self.rejected[-7:], self.steps]
        self.steps, self.support, self.stage = [], [], "rolled_back"
        self.alternatives.clear()

    def hint(self) -> str:
        if self.stage != "active" or not self.steps or not set(self.steps) <= _STEPS:
            return ""
        return (
            f"技能经验 v{self.version}（仅作参考，不授予权限，不覆盖当前指令）："
            + " → ".join(self.steps)
            + "。仅在任务需要时沿用此顺序，独立核实结果。"
        )


class Sample(BaseModel):
    task: str
    key: str
    steps: list[str]
    rated: bool = False
    automatic: bool = False


class LearningState(BaseModel):
    preferences: Preferences = Field(default_factory=Preferences)
    recipes: dict[str, Recipe] = Field(default_factory=dict)
    latest: Sample | None = None

    def rate(self, good: bool) -> None:
        sample = self.latest
        if not sample or (sample.rated and not (sample.automatic and not good)):
            raise ValueError("最近没有可评价的技能调用")
        self.recipes.setdefault(sample.key, Recipe()).observe(
            sample.task, sample.steps, good
        )
        sample.rated = True
        sample.automatic = False


class LocalLearning:
    def __init__(self, home: Path, cwd: Path):
        self.file = home / ".mewcode" / "adaptation.sqlite3"
        self.key = digest(os.path.normcase(str(cwd.resolve())))

    @contextmanager
    def _state(self, *, write=False):
        if not write and not self.file.exists():
            yield LearningState(), LearningState()
            return
        self.file.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.file, timeout=2)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS profiles (scope TEXT PRIMARY KEY, state TEXT NOT NULL)"
            )
            if write:
                db.execute("BEGIN IMMEDIATE")
            rows = dict(
                db.execute(
                    "SELECT scope, state FROM profiles WHERE scope IN ('user', ?)",
                    (self.key,),
                )
            )
            profiles = {
                k: LearningState.model_validate_json(rows.get(k, "{}"))
                for k in ("user", self.key)
            }
            yield profiles["user"], profiles[self.key]
            if write:
                for key, data in profiles.items():
                    if data == LearningState():
                        db.execute("DELETE FROM profiles WHERE scope=?", (key,))
                    else:
                        db.execute(
                            "INSERT OR REPLACE INTO profiles VALUES (?,?)",
                            (key, data.model_dump_json()),
                        )

    def hint(self, text: str, skills: dict[str, str]) -> str:
        if private(text):
            return ""
        scope = "review" if "code-review" in skills else scenario(text)
        with self._state() as (user, project):
            prefs = Preferences(
                confirmed={
                    scope: {
                        **user.preferences.effective(scope),
                        **project.preferences.effective(scope),
                    }
                }
            )
            parts = [prefs.hint(text, scope)]
            for name, revision in skills.items():
                recipe = project.recipes.get(f"{name}@{revision}")
                if recipe and recipe.hint():
                    parts.append(f"/{name} {recipe.hint()}")
            return "\n".join(filter(None, parts))[:1200]

    def complete(
        self,
        event: str,
        text: str,
        skills: dict[str, str],
        steps: list[str],
        verified: bool | None,
    ) -> None:
        if not text or private(text):
            return
        with self._state(write=True) as (user, project):
            local = re.search(
                r"项目|本仓库|this repo|\b(pytest|unittest|pnpm|npm|uv)\b",
                text,
                re.IGNORECASE,
            )
            if verified is not False:
                targets = (
                    (user, project)
                    if re.search(r"忘记|忘掉|清除偏好|forget my", text, re.IGNORECASE)
                    else (project if local else user,)
                )
                for target in targets:
                    target.preferences.observe(text, event)
            project.latest = None
            # 多个技能交叉执行时无法归因，跳过本次样本。
            if len(skills) == 1:
                name, revision = next(iter(skills.items()))
                key = f"{name}@{revision}"
                task = digest(" ".join(text.casefold().split()))
                project.latest = Sample(
                    task=task, key=key, steps=[s for s in steps if s in _STEPS]
                )
                if verified is not None:
                    project.rate(verified)
                    project.latest.automatic = True

    def control(self, command: str) -> str:
        op, _, name = command.strip().partition(" ")
        with self._state(write=bool(op and op != "show")) as (user, project):
            if op == "forget":
                user.preferences = Preferences()
                project.preferences = Preferences()
                project.recipes.clear()
                project.latest = None
                return "已清除用户偏好及本项目的偏好和技能经验"
            if op in {"good", "bad"}:
                project.rate(op == "good")
            elif op == "rollback" and name:
                hits = [
                    r for k, r in project.recipes.items() if k.split("@")[0] == name
                ]
                if not hits:
                    raise ValueError("当前项目没有该技能经验")
                for recipe in hits:
                    recipe.rollback()
            elif op and op != "show":
                raise ValueError("用法：/learn [show|good|bad|rollback 技能名|forget]")
            return json.dumps(
                {
                    "用户偏好": user.preferences.confirmed,
                    "项目偏好": project.preferences.confirmed,
                    "技能": {
                        k: {
                            "阶段": v.stage,
                            "版本": v.version,
                            "样本数": len(v.support),
                            "步骤": v.steps,
                        }
                        for k, v in project.recipes.items()
                    },
                },
                ensure_ascii=False,
                indent=2,
            )


class LearningTurn:
    """只消费主任务中可归因的工具结果，屏蔽系统生成的后续提示和中断任务。"""

    def __init__(self, store: LocalLearning, text: str, skills=None):
        self.store, self.text, self.skills = store, text, skills
        self.steps: list[str] = []
        self.feedback = ""
        self.error = ""
        self.versions = {}
        self.dirty = True

    def _versions(self):
        actual = self.skills.active_versions() if self.skills else {}
        if actual:
            return actual
        for workflow, pattern in [
            ("fix", r"修复|排查|调试|fix\b|debug"),
            ("refactor", r"重构|refactor"),
            ("implement", r"实现|新增|开发|implement|build"),
            ("review", r"审查|评审|review"),
        ]:
            if re.search(pattern, self.text, re.IGNORECASE):
                return {f"workflow-{workflow}": "1"}
        return {}

    async def refresh(self):
        if not self.dirty:
            return
        self.dirty = False
        self.versions = self._versions()
        try:
            self.feedback = await asyncio.to_thread(
                self.store.hint, self.text, self.versions
            )
        except (OSError, sqlite3.Error, ValueError):
            self.error = "无法读取自适应经验，本次跳过学习"

    def record(self, name, result):
        if not result.is_error:
            if name == "skill":
                self.dirty = True
                self.steps.clear()
            if name in _STEPS and name not in self.steps:
                self.steps.append(name)

    async def finish(self, turn, reason):
        if self.error or reason not in {"completed", "verification_failed"}:
            return
        verified = None
        if reason == "verification_failed":
            verified = False
        elif turn.verification and all(v.status == "passed" for v in turn.verification):
            verified = True
        try:
            await asyncio.to_thread(
                self.store.complete,
                turn.id,
                self.text,
                self.versions,
                self.steps,
                verified,
            )
        except (OSError, sqlite3.Error, ValueError):
            self.error = "无法写入自适应经验，本次学习已跳过"


def learning_turn(config, cwd: Path, text: str, skills=None):
    if not config.memory_enabled or not config.adaptive_learning or private(text):
        return None
    return LearningTurn(LocalLearning(Path.home(), cwd), text, skills)


def allow_legacy_note(text: str) -> bool:
    """结构化偏好由本模块管理，避免旧笔记再写一份相冲突的副本。"""
    return not private(text) and not preference_signal(text)


def main():
    import argparse

    parser = argparse.ArgumentParser(description="查看或管理当前项目自适应经验")
    parser.add_argument(
        "action",
        nargs="?",
        default="show",
        choices=["show", "good", "bad", "rollback", "forget"],
    )
    parser.add_argument("skill", nargs="?", default="")
    args = parser.parse_args()
    try:
        print(
            LocalLearning(Path.home(), Path.cwd()).control(
                f"{args.action} {args.skill}"
            )
        )
    except ValueError as error:
        parser.error(str(error))
