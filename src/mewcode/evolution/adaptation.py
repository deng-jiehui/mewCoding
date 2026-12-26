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
    requested_report,
    retractions,
    scenario,
)
from mewcode.evolution.recipe import STEPS, Recipe, RecoveryTrace

_GOOD = re.compile(
    r"(?:这次|上次|刚才)的?(?:方案|步骤|做法|处理|修复)(?:很好|不错|正确)[，, ]*(?:以后|下次)(?:继续)?(?:沿用|照做|这么做)[。！!]?"
)
_BAD = re.compile(
    r"(?:这次|上次|刚才)的?(?:方案|步骤|做法|处理|修复)(?:不对|有误|错误|不好)[，, ]*(?:以后|下次)?(?:不要|不再|别)(?:沿用|照做|这么做)[。！!]?"
)


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:24]


class Sample(BaseModel):
    task: str
    key: str
    steps: list[str]
    rated: bool = False
    positive: bool = False
    event: str = ""
    recoveries: list[str] = Field(default_factory=list)


class LearningState(BaseModel):
    preferences: Preferences = Field(default_factory=Preferences)
    recipes: dict[str, Recipe] = Field(default_factory=dict)
    latest: Sample | None = None

    def veto_recheck(self) -> bool:
        sample = self.latest
        recipe = self.recipes.get(sample.key) if sample else None
        if (
            recipe
            and recipe.recheck
            and sample
            and recipe.recheck.steps == sample.steps
        ):
            recipe.recheck = None
            sample.rated, sample.positive = True, False
            return True
        return False

    def rate(self, good: bool, *, checks="") -> None:
        sample = self.latest
        if not good and not checks and self.veto_recheck():
            return
        if not sample or (sample.rated and not (sample.positive and not good)):
            raise ValueError("最近没有可评价的技能调用")
        self.recipes.setdefault(sample.key, Recipe()).observe(
            sample.task, sample.steps, good, sample.recoveries, checks=checks
        )
        sample.rated = True
        sample.positive = good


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
        return self.guidance(text, skills)[0]

    def guidance(self, text: str, skills: dict[str, str]) -> tuple[str, bool]:
        if private(text):
            return "", False
        scope = "review" if "code-review" in skills else scenario(text)
        with self._state() as (user, project):
            # 先在只读副本上分层撤回，再计算项目覆盖后的结果。
            if resets := retractions(text):
                user.preferences.discard(resets, location="user")
                project.preferences.discard(resets, location="project")
            prefs = Preferences(
                confirmed={
                    scope: {
                        **user.preferences.effective(scope),
                        **project.preferences.effective(scope),
                    }
                }
            )
            parts = [prefs.hint(text, scope, preview_resets=False)]
            for name, revision in skills.items():
                recipe = project.recipes.get(f"{name}@{revision}")
                if recipe and recipe.hint():
                    parts.append(f"/{name} {recipe.hint()}")
            solo = prefs.effective(scope).get("delegation") == "单独执行"
            return "\n".join(filter(None, parts))[:1200], solo

    def withdraw_preferences(self, text: str) -> None:
        if resets := retractions(text):
            with self._state(write=True) as (user, project):
                user.preferences.discard(resets, location="user")
                project.preferences.discard(resets, location="project")

    def complete(
        self,
        event: str,
        text: str,
        skills: dict[str, str],
        steps: list[str],
        verified: bool | None,
        recoveries: tuple[str, ...] = (),
        previous: str | None = None,
        checks: str = "",
    ) -> None:
        if not text or private(text):
            return
        with self._state(write=True) as (user, project):
            positive = bool(_GOOD.fullmatch(text.strip()))
            if positive or _BAD.fullmatch(text.strip()):
                last = project.latest
                # 不能把另一个终端、已清空会话或上一次进程的任务当成本轮评价目标。
                if last and (previous is None or last.event == previous):
                    if not last.rated or (last.positive and not positive):
                        project.rate(positive)
                    elif not positive:
                        project.veto_recheck()
                    last.event = event
                return
            # 用户明确指定的习惯独立于代码验收，失败时不采集隐含纠正。
            for profile, location in ((user, "user"), (project, "project")):
                profile.preferences.observe(
                    text, event, location=location, explicit_only=verified is False
                )
            project.latest = None
            # 多个技能交叉执行时无法归因，跳过本次样本。
            if len(skills) == 1:
                name, revision = next(iter(skills.items()))
                key = f"{name}@{revision}"
                task = digest(" ".join(text.casefold().split()))
                project.latest = Sample(
                    task=task,
                    key=key,
                    event=event,
                    steps=[s for s in steps if s in STEPS],
                    recoveries=sorted(recoveries),
                )
                if verified is not None:
                    project.rate(verified, checks=checks)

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
                            "恢复经验": v.lessons(),
                            **({"待复核": v.recheck.status()} if v.recheck else {}),
                            "可回退版本": [r.version for r in v.history],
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
        self.trace = RecoveryTrace()
        self.previous: str | None = None
        self.feedback = ""
        self.error = ""
        self.prefer_solo = False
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
            self.feedback, self.prefer_solo = await asyncio.to_thread(
                self.store.guidance, self.text, self.versions
            )
        except (OSError, sqlite3.Error, ValueError):
            self.error = "无法读取自适应经验，本次跳过学习"

    def reminder(self) -> str:
        """把当轮汇报要求与已学步骤一起展示，读取历史时仍只返回已学经验。"""
        if not self.feedback or not self.versions:
            return self.feedback
        report = requested_report(self.text)
        if not report:
            return self.feedback
        suffix = f"\n本轮明确要求：{report}"
        return self.feedback[: 1200 - len(suffix)] + suffix

    def record_preload(self) -> None:
        """主任务首次看见获准的完整预读时，只记录步骤，不接收路径或文件内容。"""
        if "read_file" not in self.steps:
            self.steps.append("read_file")

    def record(self, name, result, *, target=""):
        self.trace.record(name, result, target=target)
        if not result.is_error:
            if name == "skill":
                self.dirty = True
                self.steps.clear()
                self.trace = RecoveryTrace()
            if name in STEPS and name not in self.steps:
                self.steps.append(name)

    async def finish(self, turn, reason):
        if self.error:
            return
        if reason not in {"completed", "verification_failed"}:
            # 撤回偏好独立于本轮代码能否按时交付，不从中断的任务采集新经验。
            if retractions(self.text):
                try:
                    await asyncio.to_thread(self.store.withdraw_preferences, self.text)
                except (OSError, sqlite3.Error, ValueError):
                    self.error = "无法撤回偏好，请检查本地存储"
            return
        verified = None
        latest = {(v.workspace, v.command): v.status for v in turn.verification}
        if reason == "verification_failed":
            verified = False
        elif latest:
            # 修复后同一工作区重跑同一条验证可以恢复。其他工作区或命令不能代替。
            if "failed" in latest.values():
                verified = False
            elif all(value == "passed" for value in latest.values()):
                verified = True
                if any(v.status == "failed" for v in turn.verification) and {
                    "edit_file",
                    "write_file",
                }.intersection(self.steps):
                    self.trace.recovered.add("verification_repair")
        checks = ""
        if (
            latest
            and verified is not None
            and all(w and command for w, command in latest)
            and set(latest.values()) <= {"passed", "failed"}
            and verified == ("failed" not in latest.values())
        ):
            checks = digest(json.dumps(sorted(latest), ensure_ascii=False))
        try:
            await asyncio.to_thread(
                self.store.complete,
                turn.id,
                self.text,
                self.versions,
                self.steps,
                verified,
                tuple(self.trace.recovered),
                self.previous,
                checks,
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
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.error(str(error))
