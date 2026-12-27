"""同一目录的多文件改动需给单写者留出修改、验证和汇报的机会。"""

from types import SimpleNamespace

import pytest

from mewcode.config import CollaborationConfig, Config
from mewcode.subagent.coordination import Collaboration
from mewcode.tools import ToolContext, default_registry
from mewcode.turn import TurnState


async def decide(
    tmp_path,
    count,
    remaining,
    *,
    prefix="",
    folders=False,
    local=True,
    configured=40,
    review=True,
    repair=True,
    workers=2,
):
    paths = []
    for i in range(count):
        name = f"part_{i}.py"
        if folders:
            name = f"src{i}/{name}"
        paths.append(name)
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"def process(x):\n    return x\n")
    prompt = "请修改" + prefix + "以下模块的转换行为，保持兼容。" + ", ".join(paths)
    settings = CollaborationConfig(
        review=review, repair_once=repair, workers=workers, max_rounds=4
    )
    config = Config(
        "openai",
        "model",
        "http://localhost/v1",
        "local",
        collaboration=settings,
        max_iterations=configured,
    )
    provider = SimpleNamespace(local_actions=local, remaining_requests=remaining)
    reg = default_registry()
    ctx = ToolContext(tmp_path, turn=TurnState())
    team = Collaboration(config, prompt)
    try:
        result = await team.plan(provider, reg, ctx, reg.specs())
        if result.mode == "parallel" and local and not prefix and not folders:
            reserved = count + 2 + int(review) + (2 if repair else 0)
            available = configured if remaining is None else remaining
            assert 2 <= len(team.tasks) <= workers
            assert len(team.tasks) * team.worker_rounds + reserved <= available
        return result, team.worker_rounds, len(ctx.read_spans)
    finally:
        await ctx.session.aclose()


@pytest.mark.parametrize(
    ("count", "remaining", "expected", "rounds"),
    [
        (3, 9, "solo", None),
        (3, 10, "parallel", 1),
        (3, 12, "parallel", 2),
        (5, 12, "parallel", 1),
        (7, 12, "solo", None),
        (7, 18, "parallel", 3),
        (8, 14, "solo", None),
        (8, 21, "parallel", 4),
    ],
)
async def test_reserve_scales_with_files_and_calls(
    tmp_path, count, remaining, expected, rounds
):
    result, worker_rounds, read = await decide(tmp_path, count, remaining)
    assert result.mode == expected
    if expected == "solo":
        assert result.block_delegation and "预算" in result.reason
    else:
        assert worker_rounds == rounds
    if count > 6:
        assert not read


@pytest.mark.parametrize(
    "options",
    [
        {"prefix": "认证权限"},
        {"prefix": "，请两个子智能体并行调查，"},
        {"folders": True},
        {"local": False},
        {"review": False},
        {"repair": False},
    ],
)
async def test_explicit_independent_or_lower_cost_work_keeps_parallelism(
    tmp_path, options
):
    result, _, _ = await decide(tmp_path, 6, 12, **options)
    assert result.mode == "parallel"


async def test_local_planning_can_use_configured_limit_without_shared_counter(tmp_path):
    result, _, _ = await decide(tmp_path, 5, None, configured=10)
    assert result.mode == "solo"
    result, _, _ = await decide(tmp_path, 5, None, configured=30)
    assert result.mode == "parallel"


async def test_keep_a_smaller_team_when_not_all_workers_fit(tmp_path):
    result, rounds, _ = await decide(tmp_path, 5, 12, workers=4)
    assert result.mode == "parallel" and rounds == 1
