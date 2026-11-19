"""未来进化器使用的窄接口；实现由 EvaluationService 提供。"""

from __future__ import annotations

from typing import Protocol

from .model import BatchDraft


class EvaluationBackend(Protocol):
    def plan(self, draft: BatchDraft | dict) -> dict:
        """冻结计划并返回批次；不调用模型。"""
        ...

    def start(self, batch_id: str) -> dict:
        """显式执行计划，受单题与全批额度约束。"""
        ...

    def result(self, run_id: str, *, full: bool = True) -> dict:
        """读取运行和评价修订，不触发求解。"""
        ...

    def learning_feedback(
        self, run_id: str, *, assessment_revision: int | None = None,
    ) -> dict:
        """读取指定修订，始终遵守当前学习用途；默认取最新评价。"""
        ...

    def compare(self, baseline_run: str, candidate_run: str) -> dict:
        """核对条件后比较已有结果。"""
        ...
