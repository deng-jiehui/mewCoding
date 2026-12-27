"""可复现的三阶段仓库任务。下一阶段的需求和评分数据不放进工作区。"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from textwrap import dedent


def encode(value) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        allow_nan=False,
        separators=(",", ":"),
    )


def source(text: str) -> str:
    return dedent(text).strip() + "\n"


@dataclass(frozen=True)
class Check:
    name: str
    data: dict
    expected: object
    public: bool = False


@dataclass(frozen=True)
class Stage:
    request: str
    checks: tuple[Check, ...]


@dataclass(frozen=True)
class Project:
    name: str
    split: str
    brief: str
    files: dict[str, str]
    reference: dict[str, str]
    legacy: tuple[Check, ...]
    stages: tuple[Stage, ...]

    def __post_init__(self):
        if not re.fullmatch(r"[a-z][a-z0-9_-]{1,48}", self.name):
            raise ValueError("无效任务名称")
        if self.split not in {"dev", "holdout", "transfer"} or len(self.stages) != 3:
            raise ValueError("分区或需求轮次不正确")
        if (
            not self.legacy
            or "app.py" not in self.files
            or not self.reference.keys() <= self.files.keys()
        ):
            raise ValueError("缺少既有行为、入口文件或参考实现")
        checks = self.checks(3)
        if len({c.name for c in checks}) != len(checks):
            raise ValueError("验收名称重复")
        for stage in self.stages:
            if not (
                any(c.public for c in stage.checks)
                and any(not c.public for c in stage.checks)
            ):
                raise ValueError("各阶段必须同时包含公开和隐藏验收")

    @property
    def fingerprint(self):
        return hashlib.sha256(encode(asdict(self)).encode()).hexdigest()

    def checks(self, stage: int, *, public=False):
        if not 0 <= stage <= 3:
            raise ValueError("阶段须在 0 至 3 之间")
        items = self.legacy + tuple(c for s in self.stages[:stage] for c in s.checks)
        return tuple(c for c in items if not public or c.public)

    def prompt(self, stage: int) -> str:
        if not 1 <= stage <= 3:
            raise ValueError("无效轮次")
        earlier = "\n".join(
            f"{i}. {s.request}" for i, s in enumerate(self.stages[: stage - 1], 1)
        )
        return (
            f"实现下面的代码变更，实际修改现有文件并完成检查。第 {stage}/3 次交付。\n"
            f"{self.brief}\n入口是 app.py 的 execute(data)，参数和返回值都为 JSON 兼容值。"
            f"可编辑文件：{', '.join(self.files)}。使用 Python 3.12 标准库，保持已有接口和输入兼容。"
            "每个请求独立。请用 run_command 执行 check 查看公开用例，不支持其他命令。"
            "不要硬编码样例。完成后简述修改和检查结果。\n"
            + (f"需继续支持的需求：\n{earlier}\n" if earlier else "")
            + "本轮新需求："
            + self.stages[stage - 1].request
        )


def select(split: str, names: list[str] | None = None) -> list[Project]:
    from .projects import PROJECTS

    rows = [
        p for p in PROJECTS if p.split == split and (names is None or p.name in names)
    ]
    if not rows or (names is not None and len(rows) != len(names)):
        raise ValueError("任务不存在、重复或所属分区不符")
    return rows
