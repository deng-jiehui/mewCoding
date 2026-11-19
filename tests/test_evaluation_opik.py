"""同步已有结果，不重新求解；待审不记零分，重试不重复外部对象。"""

from types import SimpleNamespace

from mewcode.evaluation.service import EvaluationService
from tests.test_evaluation_import import archive


class FakeClient:
    def __init__(self):
        self.traces = []
        self.spans = []
        self.experiments = []
        self.items = []
        self.dataset_items = []
        self.rest_client = SimpleNamespace(
            experiments=SimpleNamespace(
                create_experiment_items=self.add_items,
            )
        )

    def get_or_create_dataset(self, **kwargs):
        return SimpleNamespace(
            id="dataset-1",
            insert=self.insert,
            get_items=lambda: self.dataset_items,
        )

    def insert(self, items):
        for row in items:
            if not any(
                old["case_key"] == row["case_key"]
                for old in self.dataset_items
            ):
                self.dataset_items.append(
                    {**row, "id": f"item-{len(self.dataset_items)}"}
                )

    def create_experiment(self, **kwargs):
        self.experiments.append(kwargs)
        return SimpleNamespace(id=kwargs["experiment_id"])

    def trace(self, **kwargs):
        self.traces.append(kwargs)

    def span(self, **kwargs):
        self.spans.append(kwargs)

    def add_items(self, **kwargs):
        self.items.extend(kwargs["experiment_items"])

    def flush(self, **kwargs):
        return True


def test_opik_uploads_existing_runs_once_and_omits_unknown_score(tmp_path):
    from mewcode.evaluation.opik_adapter import OpikAdapter

    service = EvaluationService(tmp_path / "state")
    batch = service.import_batch(archive(tmp_path))
    client = FakeClient()
    adapter = OpikAdapter(service, client=client)
    result = adapter.sync(batch["batch_id"])
    assert result["status"] == "synced"
    assert len(client.traces) == 3
    assert len(client.experiments) == 1
    pending = next(
        row
        for row in client.traces
        if row["metadata"]["assessment"]["status"] == "pending_review"
    )
    assert pending["feedback_scores"] == []
    adapter.sync(batch["batch_id"])
    assert len(client.traces) == 3
    assert len(client.items) == 3
    assert service.store.calls(batch["batch_id"]) == 0
    run = service.batch(batch["batch_id"])["runs"][2]
    assert run["opik"]["trace_id"]
    service.assess(
        run["run_id"], solved=True, reviewer="用户", reason="复核证据"
    )
    adapter.sync(batch["batch_id"])
    assert len(client.items) == 3
    assert client.traces[-1]["feedback_scores"][0]["value"] == 1


def test_opik_failure_preserves_local_assessment(tmp_path):
    from mewcode.evaluation.opik_adapter import OpikAdapter

    service = EvaluationService(tmp_path / "state")
    batch = service.import_batch(archive(tmp_path))
    client = FakeClient()

    def offline(**kwargs):
        raise OSError("本地 Opik 未启动")

    client.get_or_create_dataset = offline
    result = OpikAdapter(service, client=client).sync(batch["batch_id"])
    assert result["status"] == "error"
    assert (
        service.batch(batch["batch_id"])["runs"][0]["assessment"]["status"]
        == "passed"
    )
