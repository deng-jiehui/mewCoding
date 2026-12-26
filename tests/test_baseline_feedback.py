"""修改前的检查仅为本机模型建议，不能变成隐式执行或绕开权限。"""

import json

import pytest

from mewcode.agent.loop import AgentLoop
from mewcode.config import CollaborationConfig, Config
from mewcode.conversation import Conversation
from mewcode.providers.base import Done, TextDelta, ToolCallDone
from mewcode.providers.openai import OpenAIProvider
from mewcode.subagent.coordination import Collaboration
from mewcode.tools import ToolContext, ToolResult, default_registry


def test_only_explicit_simple_command_is_suggested():
    from mewcode.agent.progress import requested_baseline

    commands = ("pytest -q",)
    for prompt in (
        "修复注册逻辑。请用 run_command 执行 pytest -q 查看差异。",
        "请运行 `pytest -q`，按失败原因修复。",
        "请使用 run_command 执行 pytest -q 查看差异。不要重写模块。交付时附上检查结果。",
        "Fix registration. Please run `pytest -q`.",
    ):
        assert requested_baseline(prompt, commands)
    for prompt in (
        "依赖 pytest -q",
        "不要运行 pytest -q",
        "最后再运行 pytest -q",
        "修复之后，请运行 pytest -q",
        "测试示例：请运行 pytest -q",
        "请运行 pytest -q sensitive",
        "请运行 pytest -q; echo hi",
        "请运行 pytest -qq",
        "Do not run pytest -q",
        "Please run pytest -q after editing.",
        "Run pytest -q only after I approve.",
        "```\n请运行 pytest -q\n```",
        "请运行 pytest -q。先不要运行。",
    ):
        assert not requested_baseline(prompt, commands)
    assert not requested_baseline("Run smoke.py", ("smoke",))
    assert not requested_baseline("请运行 smoke，改完以后才能执行。", ("smoke",))
    assert not requested_baseline("Run tool.sh | cat", ("tool.sh | cat",))
    assert not requested_baseline("Run pytest", ())
    assert not requested_baseline("Run pytest", ("pytest", "other"))


async def interact(
    tmp_path,
    monkeypatch,
    *,
    trusted=True,
    allow=True,
    expose=True,
    configured=True,
    prompt="请运行 pytest -q。",
    rounds=6,
    local=True,
    compact=False,
):
    (tmp_path / "first.py").write_bytes(b"def cost():\n    return 2\n")
    (tmp_path / "second.py").write_bytes(b"from first import cost\n")
    task = "修改 first.py 和 second.py 以计算成本。" + prompt
    url = "http://localhost/v1" if local else "https://example.org/v1"
    config = Config(
        "openai",
        "test",
        url,
        "x",
        collaboration=CollaborationConfig(mode="lead"),
    )
    context = ToolContext(tmp_path)
    reg = default_registry()
    tools = reg.specs()
    if not allow:
        context.allowed_tools = {s.name for s in tools if s.name != "run_command"}
    if not expose:
        tools = [s for s in tools if s.name != "run_command"]
    requests, executions = [], []

    async def check(ctx, command, **kw):
        executions.append(command)
        return ToolResult("ok", executed=True, exit_code=0)

    monkeypatch.setattr(reg.get("run_command"), "run", check)

    class Model(OpenAIProvider):
        async def stream(self, messages, *, system=None, tools=None):
            requests.append(
                json.dumps(self._payload(messages, system, tools), ensure_ascii=False)
            )
            if len(requests) == 1:
                yield ToolCallDone("seen", "read_file", {"path": "second.py"})
            else:
                yield TextDelta("需额外说明。")
            yield Done("stop", None)

    class Compact:
        async def before_request(self, conv, provider):
            from mewcode.providers.base import Message

            return [Message("user", "摘要")], []

    provider = Model(config)
    conv = Conversation()
    conv.add("user", task)
    loop = AgentLoop(
        provider,
        reg,
        context,
        collaboration=Collaboration(config, task),
        verification_commands=("pytest -q",) if configured else (),
        verification_trusted=trusted,
        compactor=Compact() if compact else None,
        max_iterations=rounds,
    )
    try:
        async for _ in loop.run(conv, system="test", tools=tools):
            pass
        assert not executions
        assert "改动前先核对" not in str(conv.messages)
        return requests
    finally:
        await provider._client.aclose()
        await context.session.aclose()


async def test_baseline_keeps_model_in_charge(tmp_path, monkeypatch):
    requests = await interact(tmp_path, monkeypatch)
    assert "改动前先核对" in requests[0]
    assert "已有依据时立即调用编辑工具" not in requests[0]
    assert "edit_file" in requests[0] and "run_command" in requests[0]
    assert all("改动前先核对" not in body for body in requests[1:])


@pytest.mark.parametrize(
    "options",
    [
        {"trusted": False},
        {"configured": False},
        {"allow": False},
        {"expose": False},
        {"local": False},
        {"prompt": "请不要运行 pytest -q。"},
        {"compact": True},
        {"rounds": 4},
    ],
)
async def test_no_suggestion_without_scope(tmp_path, monkeypatch, options):
    requests = await interact(tmp_path, monkeypatch, **options)
    assert all("改动前先核对" not in body for body in requests)


def advertised(request):
    return {
        item["function"]["name"]: item["function"]
        for item in json.loads(request)["tools"]
    }


async def test_first_choice_can_reproduce_a_named_check_without_duplicate_discovery(
    tmp_path, monkeypatch
):
    first, second = await interact(tmp_path, monkeypatch)
    initial = advertised(first)
    assert next(iter(initial)) == "run_command"
    assert not {"search_code", "find_files"} & initial.keys()
    assert {"read_file", "edit_file"} <= initial.keys()
    check = initial["run_command"]["parameters"]["properties"]
    assert check["command"]["enum"] == ["pytest -q"]
    assert check["timeout"]["maximum"] == 600
    normal = advertised(second)
    assert {"search_code", "find_files"} <= normal.keys()
    assert "enum" not in normal["run_command"]["parameters"]["properties"]["command"]


@pytest.mark.parametrize(
    "options",
    [
        {"prompt": "请运行 pytest -q。还需要搜索调用方。"},
        {"prompt": "请运行 pytest -q。先用 search_code 查依赖。"},
        {"prompt": "Please run pytest -q. Search for downstream users."},
        {"prompt": "请运行 pytest -q。执行前等我确认。"},
        {"prompt": "请运行 pytest -q。另需修改 missing.py。"},
        {"rounds": 4},
        {"trusted": False},
        {"configured": False},
        {"compact": True},
        {"local": False},
        {"allow": False},
    ],
)
async def test_do_not_remove_search_or_focus_execution_outside_scope(
    tmp_path, monkeypatch, options
):
    first = advertised((await interact(tmp_path, monkeypatch, **options))[0])
    assert {"search_code", "find_files"} <= first.keys()
    assert "enum" not in first["run_command"]["parameters"]["properties"]["command"]


@pytest.mark.parametrize(
    "fields",
    [
        {"command": False},
        {"command": True},
        {"command": {"type": "string", "enum": ["other"]}},
        {"command": {"type": "string", "pattern": "^restricted$"}},
        {"command": {"$ref": "other"}},
        None,
    ],
)
def test_custom_check_schema_is_never_overwritten(fields):
    from mewcode.agent.progress import prioritize_check
    from mewcode.providers.base import ToolSpec

    spec = ToolSpec(
        "run_command",
        "第三方工具",
        {"type": "object", "properties": fields, "required": ["command"]},
    )
    tools = [ToolSpec("find_files", "查找", {}), spec]
    assert prioritize_check(tools, "请运行 pytest -q。", "pytest -q") is tools
