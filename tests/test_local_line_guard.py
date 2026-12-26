"""本机行编辑误删外层定义时，保护可用版本并保留原读取凭证。"""

import pytest

from mewcode.agent.events import ToolCallEnd
from mewcode.agent.loop import AgentLoop
from mewcode.config import CollaborationConfig, Config
from mewcode.conversation import Conversation
from mewcode.providers.base import Done, TextDelta, ToolCallDone
from mewcode.subagent.coordination import Collaboration
from mewcode.tools import ToolContext, ToolResult, default_registry

ORIGINAL = (
    "# 模块入口\r\n"
    "class Register:\r\n"
    "    current = 1\r\n"
    "    def name(self):\r\n"
    "        return str(self.current)\r\n"
)


async def run_edit(
    tmp_path,
    *,
    local=True,
    trusted=True,
    check=True,
    source=ORIGINAL,
    path="entry.py",
    repair=False,
    method="lines",
):
    file = tmp_path / path
    file.write_bytes(source.encode())
    ctx = ToolContext(tmp_path)
    reg = default_registry()
    config = Config(
        "openai",
        "fixture",
        "http://127.0.0.1:1212/v1",
        "model",
        collaboration=CollaborationConfig(mode="lead"),
    )

    async def verify(ctx, command, **kwargs):
        return ToolResult("ok", False, 0, True)

    reg.get("run_command").run = verify

    class Model:
        local_actions = local
        step = 0

        async def stream(self, messages, *, system, tools):
            self.step += 1
            if self.step == 1 and method == "overwrite_first":
                yield ToolCallDone(
                    "direct",
                    "write_file",
                    {"path": path, "content": "if (private_marker"},
                )
            elif self.step == 2 and method in {"exact", "overwrite"}:
                if method == "overwrite":
                    yield ToolCallDone(
                        "overwrite",
                        "write_file",
                        {"path": path, "content": "if (private_marker"},
                    )
                else:
                    yield ToolCallDone(
                        "exact",
                        "edit_file",
                        {
                            "path": path,
                            "old_string": "current = 1",
                            "new_string": "current = (private_marker",
                        },
                    )
            elif self.step == 1:
                yield ToolCallDone(
                    "open", "read_file", {"path": path, "offset": 2, "limit": 2}
                )
            elif (self.step == 2 and method == "lines") or (self.step == 3 and repair):
                if self.step == 3:
                    assert file.read_bytes() == source.encode()
                yield ToolCallDone(
                    str(self.step),
                    "edit_file",
                    {
                        "path": path,
                        "start_line": self.step,
                        "end_line": 3,
                        "new_string": "    current = 2",
                    },
                )
            else:
                yield TextDelta("结束")
            yield Done("stop", None)

    task = f"修改 {path} 的初始值"
    conv = Conversation()
    conv.add("user", task)
    loop = AgentLoop(
        Model(),
        reg,
        ctx,
        max_iterations=4,
        collaboration=Collaboration(config, task),
        verification_commands=("verify",) if check else (),
        verification_trusted=trusted,
    )
    try:
        events = [ev async for ev in loop.run(conv, system="lead", tools=reg.specs())]
    finally:
        await ctx.session.aclose()
    return (
        ctx.turn,
        file.read_bytes(),
        [
            ev.result
            for ev in events
            if isinstance(ev, ToolCallEnd) and ev.name in {"edit_file", "write_file"}
        ],
    )


async def test_preflight_protects_module_and_authorizes_only_the_same_version(tmp_path):
    turn, data, (bad, good) = await run_edit(tmp_path, repair=True)
    assert bad.is_error and "缩进" in bad.content and "未写入" in bad.content
    assert "target" not in bad.content and "Register" not in bad.content
    assert not good.is_error and len(turn.changes) == 1
    assert data == ORIGINAL.replace("current = 1", "current = 2").encode()


async def test_failed_preflight_keeps_no_fake_change_or_validation(tmp_path):
    turn, data, (bad,) = await run_edit(tmp_path)
    assert bad.is_error and data == ORIGINAL.encode()
    assert not turn.changes and not turn.verification


@pytest.mark.parametrize(
    "options",
    [
        {"local": False},
        {"trusted": False},
        {"check": False},
        {"path": "entry.txt"},
        {"source": ORIGINAL + "if (\n"},
    ],
)
async def test_leave_partial_edit_workflows_and_broken_inputs_available(
    tmp_path, options
):
    _, result, (change,) = await run_edit(tmp_path, **options)
    assert not change.is_error
    assert b"current = 2" in result


@pytest.mark.parametrize("method", ["overwrite", "overwrite_first", "exact"])
async def test_valid_python_stays_usable_across_replacement_methods(tmp_path, method):
    turn, data, (bad,) = await run_edit(tmp_path, method=method)
    assert data == ORIGINAL.encode() and not turn.changes and not turn.verification
    assert bad.is_error and "预检未写入" in bad.content
    assert "private_marker" not in bad.content and "Register" not in bad.content
    assert (
        "第 4 列" in bad.content
        if method.startswith("overwrite")
        else "第 3 行" in bad.content
    )
    assert "圆括号" in bad.content and "闭合" in bad.content


async def test_rejected_overwrite_still_allows_editing_known_lines(tmp_path):
    turn, data, (bad, good) = await run_edit(tmp_path, method="overwrite", repair=True)
    assert bad.is_error and not good.is_error and len(turn.changes) == 1
    assert data == ORIGINAL.replace("current = 1", "current = 2").encode()


@pytest.mark.parametrize(
    "options",
    [
        {"local": False},
        {"trusted": False},
        {"check": False},
        {"path": "entry.txt"},
        {"source": "if ("},
    ],
)
async def test_do_not_apply_overwrite_guard_outside_local_verified_edits(
    tmp_path, options
):
    _, data, (change,) = await run_edit(tmp_path, method="overwrite", **options)
    assert not change.is_error and b"private_marker" in data


def test_preflight_explains_lost_separator_without_showing_file_contents():
    from mewcode.tools.definitions import guard_python

    old = b"options = {\n    'token_name': 1,\n    'setting': 2,\n}\n"
    missing = old.decode().replace("1,", "10")
    with pytest.raises(ValueError) as failure:
        guard_python(missing, original=old)
    assert "逗号" in str(failure.value)
    assert "token_name" not in str(failure.value)
