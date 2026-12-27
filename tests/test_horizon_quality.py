"""让每个项目带着一个常见边界错误运行，验证隐藏验收有额外区分度。"""

import os

import pytest

from mewcode.evaluation.horizon.projects import PROJECTS
from mewcode.evaluation.horizon.scoring import grade, resolve_image

# 只改参考实现。被测模型、提示和真值完全不变。
MUTATIONS = {
    "occupancy": (
        "usage.py",
        "if active > peak:",
        "if active >= peak:",
        "错误选择最后一次峰值",
    ),
    "podium": ("records.py", "if index >= 0", "if index > 0", "忽略第零项撤销"),
    "inventory": ("ledger.py", "key in holds or not", "not", "重复预留占用库存"),
    "telemetry": (
        "ingest.py",
        "if len(row)==4 else",
        "if len(row)==4 and row[3] else",
        "丢失空字符串事件号",
    ),
    "routes": (
        "pathfinder.py",
        "hops if limit is not None else None",
        "None",
        "剪掉较贵但步数更短的前缀",
    ),
    "invoice": ("returns.py", "0<=index<len(lines)", "index<len(lines)", "接受负索引"),
    "scheduler": (
        "schedule.py",
        "jobs.index(job)",
        "waiting.index(job)",
        "按重排队顺序打破平局",
    ),
    "catalog": (
        "output.py",
        "len(rows) > limit",
        "len(rows) >= limit",
        "整页误报下一页",
    ),
    "notebook": (
        "anchors.py",
        'or "section"',
        'or "heading"',
        "空锚点使用错误的缺省名",
    ),
    "patchset": ("commands.py", "work.future.clear()", "pass", "新变更未清空重做栈"),
}


def test_task_coverage_and_mutation_locations():
    assert set(MUTATIONS) == {p.name for p in PROJECTS}
    for task in PROJECTS:
        file, old, new, _ = MUTATIONS[task.name]
        assert task.reference[file].count(old) == 1
        assert old != new
        assert len(task.files) >= 3
        assert len(task.checks(3)) >= 15
        for i in range(1, 4):
            stage = task.stages[i - 1]
            assert sum(not c.public for c in stage.checks) >= 3


def run_mutation(task, image):
    file, old, new, description = MUTATIONS[task.name]
    files = {**task.files, **task.reference}
    files[file] = files[file].replace(old, new, 1)
    rows = grade(files, task.checks(3), image)
    return {
        "case": task.name,
        "error": description,
        "visible_failures": [
            r["name"] for r in rows if not r["passed"] and r["public"]
        ],
        "hidden_failures": [
            r["name"] for r in rows if not r["passed"] and not r["public"]
        ],
    }


@pytest.mark.parametrize("task", PROJECTS, ids=lambda t: t.name)
def test_one_mutation_per_project_survives_public_but_not_hidden(task):
    if not (image := os.environ.get("MEW_TEST_HORIZON_IMAGE")):
        pytest.skip("需要显式指定 Python 3.12 Docker 镜像")
    result = run_mutation(task, resolve_image(image))
    assert not result["visible_failures"], result
    assert result["hidden_failures"], result
