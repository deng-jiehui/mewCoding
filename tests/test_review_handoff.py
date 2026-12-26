"""复核交接优先保留可核对的实际行。"""

import json

import pytest

from mewcode.agent.loop import AgentLoop
from mewcode.config import CollaborationConfig, Config
from mewcode.conversation import Conversation
from mewcode.providers.base import Done, TextDelta, ToolCallDone
from mewcode.subagent.coordination import Collaboration, _Readers
from mewcode.tools import ToolContext, ToolResult, default_registry


def item(path, number, quote):
    return {"path": path, "line": number, "quote": quote, "observation": "检查共享约束"}


@pytest.mark.parametrize("mode", ["search_code", "read_file"])
def test_overflow_cannot_displace_supporting_context(mode):
    reader = _Readers(default_registry(), {"read_file", "search_code"})
    reader.excerpt_limit = 6
    for name in ["first.py", "second.py", "third.py"]:
        reader.record("read_file", {"path": name}, ToolResult("header\n1│alpha"))
    lines = [f"result = resource.get({n})" for n in range(1, 27)]
    lines[21] = "def earlier_contract(key):"
    lines[22] = "    return lines[key]"
    raw = (
        "header\n" + "\n".join(f"{i}│{text}" for i, text in enumerate(lines, 1))
        if mode == "read_file"
        else "\n".join(f"api.py:{i}: {text}" for i, text in enumerate(lines, 1))
    )
    reader.record(
        mode, {"path": "api.py" if mode == "read_file" else "."}, ToolResult(raw)
    )
    expected = item("api.py", 23, "return lines[key]")
    verified = reader.verified(json.dumps({"findings": [expected]}))
    assert verified == [expected]
    old = [row.copy() for row in reader.snippets]
    selected = reader.handoff(verified, 450)
    assert reader.snippets == old
    assert len(selected) == 3
    assert "earlier_contract" in selected[0]["excerpt"]
    assert "return lines[key]" in selected[0]["excerpt"]
    assert all(len(row["excerpt"]) <= 450 for row in selected)
    assert not selected[0]["complete"]
    assert selected[1]["path"] == "first.py"


def test_invalid_or_hidden_lines_are_not_reconstructed():
    reader = _Readers(default_registry(), {"read_file"})
    reader.record(
        "read_file", {"path": "a.py"}, ToolResult("header\n1│x=1\n2│password=abc_12345")
    )
    ctx = reader.handoff([], 450)
    assert len(ctx) == 1
    assert "password" not in ctx[0]["excerpt"]
    assert "x=1" in ctx[0]["excerpt"]
    assert not ctx[0]["complete"]


async def test_review_looks_beyond_the_first_passing_check(tmp_path):
    (tmp_path / "models.py").write_text(
        "def reset():\n    return True\n", encoding="utf8"
    )
    (tmp_path / "calls.py").write_text(
        "formerly = reset()\nuse_reset(formerly)\n", encoding="utf8"
    )

    class Model:
        def __init__(self):
            self.main = []
            self.audit = []

        async def stream(self, messages, *, system=None, tools=None):
            text = str(messages)
            if system == "lead":
                self.main.append(text)
                if len(self.main) == 1:
                    yield ToolCallDone(
                        "new",
                        "write_file",
                        {
                            "path": "models.py",
                            "content": "def reset():\n    return None\n",
                        },
                    )
                else:
                    yield TextDelta("已复核")
            elif "独立复核" not in text:
                yield TextDelta("没有调查结论")
            elif tools:
                self.audit.append(text)
                yield ToolCallDone("more", "read_file", {"path": "calls.py"})
            else:
                self.audit.append(text)
                yield TextDelta(
                    json.dumps(
                        {"findings": [item("calls.py", 2, "use_reset(formerly)")]}
                    )
                )
            yield Done("stop", {"input_tokens": 8, "output_tokens": 3})

    agent = Model()
    task = "重构前端的登录流程和后端 API，再补数据库迁移回归测试"
    ctx = ToolContext(tmp_path)
    cfg = Config(
        "openai",
        "fixture",
        "https://example.org",
        "dummy",
        collaboration=CollaborationConfig(max_rounds=2),
    )
    reg = default_registry()
    loop = AgentLoop(agent, reg, ctx, collaboration=Collaboration(cfg, task))
    conv = Conversation()
    conv.add("user", task)
    try:
        async for _ in loop.run(
            conv, system="lead", tools=reg.specs_filtered(allowed=ctx.allowed_tools)
        ):
            pass
    finally:
        await ctx.session.aclose()
    state = ctx.turn
    assert len(agent.audit) == 2
    assert "另一条" in agent.audit[0] and "调用方" in agent.audit[0]
    assert "只返回 JSON" not in agent.audit[0]
    assert "只返回 JSON" in agent.audit[1]
    assert "实际读取的调用方" in agent.audit[1]
    assert "use_reset(formerly)" in agent.main[-1]
    assert "未覆盖" in agent.main[-1]
    assert state.coordination.workers[-1].verified_findings == 1


def test_only_two_verified_observations_are_returned():
    readers = _Readers(default_registry(), {"read_file"})
    readers.record(
        "read_file",
        {"path": "a.py"},
        ToolResult("header\n1│begin()\n2│middle()\n3│end()"),
    )
    items = [
        item("a.py", i, s) for i, s in enumerate(("begin()", "middle()", "end()"), 1)
    ]
    assert readers.verified(json.dumps({"findings": items})) == items[:2]
