"""短输出恢复只在已授权的本地编程任务内生效。"""

import pytest

from mewcode.agent.events import AgentDone, CoordinationOut, TextOut, ToolCallStart
from mewcode.agent.loop import AgentLoop
from mewcode.config import CollaborationConfig, Config
from mewcode.conversation import Conversation
from mewcode.providers.base import Done, TextDelta, ToolCallDone
from mewcode.subagent.coordination import Collaboration
from mewcode.tools import ToolContext, default_registry


async def exercise(
    root,
    *,
    local=True,
    reason="length",
    repeated=False,
    left=None,
    limit=4,
    repair=True,
    read_only=False,
    task="请修改 script.py 里的变量",
):
    results = []
    cfg = Config(
        "openai",
        "dummy",
        "http://localhost:1234/v1",
        "unused",
        collaboration=CollaborationConfig(mode="lead", repair_once=repair),
    )

    class Model:
        local_actions = local
        remaining_requests = left

        async def stream(self, messages, *, system=None, tools=None):
            results.append(str(messages))
            if len(results) == 1 or repeated:
                yield TextDelta("截断的草稿")
                yield ToolCallDone(
                    "lost", "write_file", {"path": "lost.py", "content": "unsafe"}
                )
                yield Done(reason, None)
            elif len(results) == 2:
                yield ToolCallDone(
                    "real", "write_file", {"path": "script.py", "content": "n = 3"}
                )
                yield Done("tool_calls", None)
            else:
                yield TextDelta("更新完成")
                yield Done("stop", None)

    registry = default_registry()
    ctx = ToolContext(root, allow_read_only=read_only)
    conv = Conversation()
    conv.add("user", task)
    loop = AgentLoop(
        Model(),
        registry,
        ctx,
        max_iterations=limit,
        collaboration=Collaboration(cfg, task),
    )
    try:
        events = [
            e
            async for e in loop.run(
                conv, system="system", tools=registry.specs(read_only_only=read_only)
            )
        ]
    finally:
        await ctx.session.aclose()
    assert not (root / "lost.py").exists()
    assert all(x.id != "lost" for x in events if isinstance(x, ToolCallStart))
    return results, events, conv


@pytest.mark.parametrize("reason", ["length", "max_tokens"])
async def test_local_truncation_discards_draft_and_can_retry_once(tmp_path, reason):
    requests, events, conv = await exercise(tmp_path, reason=reason)
    assert events[-1] == AgentDone("completed")
    assert len(requests) == 3
    assert "输出上限" in requests[1] and "截断的草稿" not in requests[1]
    assert "截断的草稿" not in str(conv.messages)
    assert any(isinstance(e, CoordinationOut) and "截断" in e.message for e in events)
    assert "".join(e.text for e in events if isinstance(e, TextOut)) == "更新完成"
    assert (tmp_path / "script.py").read_text() == "n = 3"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"local": False},
        {"left": 1},
        {"limit": 2},
        {"repair": False},
        {"read_only": True},
        {"task": "解释 script.py 的代码"},
        {"reason": "model_context_window_exceeded"},
    ],
)
async def test_retry_does_not_extend_permissions_or_budget(tmp_path, kwargs):
    requests, events, _ = await exercise(tmp_path, **kwargs)
    assert len(requests) == 1
    assert events[-1] == AgentDone("truncated")


async def test_second_truncation_is_terminal(tmp_path):
    requests, events, _ = await exercise(tmp_path, repeated=True)
    assert len(requests) == 2
    assert events[-1] == AgentDone("truncated")
    assert not (tmp_path / "script.py").exists()
