"""Skill 使用记录；只关联实际观察，不读取或复制另一套证据正文。"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import shlex

from mewcode.skills.model import ScriptTool
from mewcode.skills.version import digest, file_digest
from mewcode.tools.base import current_execution


_preparing = ContextVar("preparing_skill", default=None)


def _script_path(command: str, cwd: Path) -> Path | None:
    """仅确认直接 Python 文件入口；复杂 shell 不猜测实际脚本。"""
    if any(char in command for char in "&|;<>%!$`\r\n"):
        return None
    try:
        parts = shlex.split(command, posix=os.name != "nt")
    except ValueError:
        return None
    parts = [part.strip('"') for part in parts]
    if not parts:
        return None
    interpreter = Path(parts[0]).stem.lower()
    if not (interpreter in {"python", "python3", "py"}
            or interpreter.startswith("python3.")):
        return None
    i = 1
    while i < len(parts):
        part = parts[i]
        if part in {"-B", "-u", "-I", "-E", "-s", "-S"}:
            i += 1
        elif part == "-X" and i + 1 < len(parts):
            i += 2
        else:
            break
    if i == len(parts) or parts[i].startswith("-"):
        return None
    path = Path(parts[i])
    if path.suffix != ".py":
        return None
    return (cwd / path).resolve()


class SkillUsageTracker:
    def __init__(self, conv, skills, *, agent_id="main"):
        self.conv = conv
        self.skills = skills
        self.parent_session_path = None
        self.agent_id = agent_id

    @contextmanager
    def preparing(self, skill):
        token = _preparing.set(skill)
        try:
            yield
        finally:
            _preparing.reset(token)

    def record(self, skill, event, *, name=None, **details):
        sink = getattr(self.conv.listener, "record_event", None)
        if sink is None:
            return
        execution = current_execution.get()
        row = {
            "t": "skill", "schema_version": 1, "event": event,
            "at": datetime.now(timezone.utc).isoformat(),
            "skill": skill.stub.name if skill else name,
            "agent_id": self.agent_id,
            "activation_id": skill.activation_id if skill else None,
            "content_hash": skill.content_hash if skill else None,
            "version_complete": bool(
                skill and skill.content_hash
                and all(h for _, h in skill.resource_hashes)
            ),
            "parent_session_path": self.parent_session_path,
            "call_id": execution.call_id if execution else None,
            **details,
        }
        try:
            if not sink(row):
                logging.getLogger(__name__).warning("Skill 使用记录未写入会话存档")
        except Exception:
            logging.getLogger(__name__).exception("Skill 使用记录写入失败")

    def _current(self):
        current = {skill.stub.name: skill for skill in self.skills()}
        preparing = _preparing.get()
        if preparing is not None:
            current[preparing.stub.name] = preparing
        return list(current.values())

    def _targets(self, execution):
        name, args = execution.name, execution.arguments
        for skill in self._current():
            root = skill.stub.source.parent.resolve()
            if name == "read_file" and isinstance(args.get("path"), str):
                path = (execution.context.cwd / args["path"]).resolve()
                if path.is_relative_to(root / "references"):
                    yield skill, "reference", path
            elif isinstance(execution.tool, ScriptTool):
                if execution.tool in skill.script_tools:
                    yield skill, "script", execution.tool._script.resolve()
            elif name == "run_command":
                path = _script_path(str(args.get("command", "")),
                                    execution.context.cwd)
                relative = (
                    path.relative_to(root).as_posix()
                    if path is not None and path.is_relative_to(root) else None
                )
                if relative in dict(skill.resource_hashes):
                    yield skill, "script", path
                elif _preparing.get() is None:
                    yield skill, "command", None

    def __call__(self, phase, execution):
        key = id(self)
        if phase == "begin":
            execution.observations[key] = [
                (skill, kind, path, None)
                for skill, kind, path in self._targets(execution)
            ]
            return
        if phase == "start":
            execution.observations[key] = [
                (skill, kind, path,
                 file_digest(path) if kind == "script" else None)
                for skill, kind, path, _ in execution.observations.get(key, [])
            ]
            return
        result = execution.result
        for skill, kind, path, before in execution.observations.get(key, []):
            if execution.cancelled:
                status = "cancelled"
            elif result is None:
                status = "unknown"
            elif result.is_error or result.exit_code not in {None, 0}:
                status = "failed"
            elif kind != "reference" and result.exit_code is None:
                status = "unknown"
            else:
                status = "succeeded"
            details = {
                "execution_id": execution.execution_id,
                "call_id": execution.call_id,
                "status": status, "started": execution.started,
                "exit_code": result.exit_code if result else None,
                "result_sha256": digest((result.raw_content or result.content)
                                        .encode("utf-8")) if result else None,
            }
            if path is not None:
                relative = path.relative_to(skill.stub.source.parent.resolve())
                relative = relative.as_posix()
                actual = (
                    result.resource_hash if kind == "reference" and result
                    and result.resource_hash else before
                )
                after = (file_digest(path) if kind == "script"
                         and execution.started else actual)
                expected = dict(skill.resource_hashes).get(relative)
                details.update(
                    resource=relative, resource_hash=actual,
                    resource_hash_after=after,
                    activation_resource_hash=expected,
                    version_match=(actual == expected and actual == after
                                   if actual and expected and after else None),
                )
                if kind == "reference":
                    details.update(
                        offset=execution.arguments.get("offset", 1),
                        limit=execution.arguments.get("limit"),
                    )
            else:
                details["script_identity"] = "unknown"
                details["association"] = "active_context"
            self.record(skill, kind, **details)
