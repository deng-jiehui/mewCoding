"""新增多轮项目和旧分组严格分开，禁止把后续需求传到前一轮。"""

from mewcode.evaluation.horizon.runner import arguments
from mewcode.evaluation.horizon.suite import select


def test_transfer_is_independent_and_stays_within_the_previous_protocol():
    cases = select("transfer")
    assert [q.name for q in cases] == ["occupancy", "podium"]
    assert [len(q.files) for q in cases] == [7, 4]
    old = select("dev") + select("holdout")
    assert len(old) == 8
    assert not {c.name for c in cases} & {c.name for c in old}
    for case in cases:
        assert len(case.stages) == 3 and len(case.legacy) >= 2
        for i in [1, 2, 3]:
            assert len(case.checks(i, public=True)) == 1 + i * 2
            assert all(s.request not in case.prompt(i) for s in case.stages[i:])
            assert all(s.request in case.prompt(i) for s in case.stages[:i])
        assert len(case.checks(3)) == 17
    cli = arguments(["calibrate", "--split", "transfer", "--output", "unused"])
    assert cli.split == "transfer"
