"""给执行中的主任务压缩错误类别，不二次传播日志中的用户信息。"""

import json

import pytest

from mewcode.agent.progress import TurnProgress
from mewcode.providers.base import ToolCallDone
from mewcode.tools import ToolResult


@pytest.mark.parametrize(
    "fault,topic",
    [
        ("ValueError: too many values to unpack (expected 3)", "解包"),
        ("ValueError: not enough values to unpack (expected 2, got 1)", "解包"),
        (
            "TypeError: run() missing 1 required positional argument: 'private'",
            "调用参数",
        ),
        ("TypeError: f() got an unexpected keyword argument 'private'", "调用参数"),
        ("TypeError: f() takes 2 positional arguments but 3 were given", "调用参数"),
        ("KeyError: 'private'", "缺失"),
        ("IndexError: list index out of range", "越界"),
        ("NameError: name 'private' is not defined", "作用域"),
        ("AttributeError: 'NoneType' object has no attribute 'private'", "空值"),
        ("SyntaxError: invalid syntax", "语法"),
    ],
)
def test_failure_hints_are_derived_from_categories_not_raw_exceptions(fault, topic):
    from mewcode.tools.diagnostics import failure_hint

    message = (
        "Traceback\n  File /host/private/person/main.py, line 123\n" + fault + "\n"
    )
    log = json.dumps({"error": message}) + " command: leak-data"
    hint = failure_hint(log)
    assert topic in hint
    assert all(
        v not in hint for v in ["private", "leak-data", "/host", "main.py", "123"]
    )
    assert len(hint) < 260
    assert failure_hint(log * 4) == hint


def test_unrelated_or_contradictory_logs_do_not_become_instructions():
    from mewcode.tools.diagnostics import failure_hint

    assert failure_hint("edit denied") == ""
    assert failure_hint("foo = 'KeyError: accidental'") == ""
    assert failure_hint("NameError: name 'x' is not defined\n" + " " * 75000) == ""
    value = failure_hint(
        "NameError: bad\nKeyError: x\nSyntaxError: unknown\nIndexError: bad"
    )
    assert len(value) < 260 and "越界" in value


def test_progress_only_explains_executed_failed_commands():
    state = TurnProgress()
    log = "Traceback\nValueError: too many values to unpack (expected 5)"
    command = ToolCallDone("c", "run_command", {"command": "check"})
    state.observe(
        [command], {"c": ToolResult(log, is_error=True, executed=True, exit_code=1)}
    )
    assert "解包" in state.hint(True, 3)
    assert "解包" not in state.hint(True, 1)
    assert "解包" not in state.hint(False, 4)
    state.observe([command], {"c": ToolResult(log, is_error=True)})
    assert "解包" not in state.hint(True, 3)
    state.observe([command], {"c": ToolResult(log, executed=True, exit_code=0)})
    assert "解包" not in state.hint(True, 3)


def test_long_one_line_verification_retains_failure_end_and_respects_redaction():
    from types import SimpleNamespace

    from mewcode.config import Config
    from mewcode.subagent.coordination import Collaboration

    detail = json.dumps(
        {"trace": "x" * 700 + "\nValueError: too many values to unpack (expected 2)"}
    )
    untrusted = "api_key=private-value " + "x" * 500 + " internal-tail"
    check = SimpleNamespace(status="failed", output=detail + "\n" + untrusted)
    agent = Collaboration(
        Config("openai", "m", "http://localhost", "x"), "修复运行失败"
    )
    agent.ctx = SimpleNamespace(turn=SimpleNamespace(verification=[check]))
    agent.verification_feedback()
    assert "ValueError" in agent.feedback and "解包" in agent.feedback
    assert "private-value" not in agent.feedback
    assert "internal-tail" not in agent.feedback
    assert len(agent.feedback) < 800


@pytest.mark.parametrize(
    ("message", "keyword"),
    [
        ("TypeError: '<' not supported between instances of 'str' and 'int'", "比较"),
        ('TypeError: can only concatenate str (not "int") to str', "类型"),
        ('Expected: {"id":1}, actual: {"id":1,"private_tag":null}', "额外"),
        ('预期 {"data":[]}\n实际 {}', "缺少"),
        ('期望 {"name":"a"}，实际 {"result":{"name":"a","private_tag":{}}}', "额外"),
        ("Expected: [1,2]. Received: [1]", "序列长度"),
    ],
)
def test_result_shape_summary_never_exposes_keys_or_values(message, keyword):
    from mewcode.tools.diagnostics import failure_hint

    hint = failure_hint(message)
    assert keyword in hint
    assert "private_tag" not in hint and "name" not in hint


def test_trace_locations_only_select_unambiguous_changed_paths():
    from mewcode.tools.diagnostics import trace_locations

    paths = ["lib/run.py", "other/run.py", "store.py", "unused.py"]
    details = (
        '  File "/build/app/lib/run.py", line 78, in start\n'
        '  File "/build/store.py", line 41, in save\n'
        '  File "/secret/config.py", line 8, in info\n'
        '  File "/repo/../unused.py", line 3, in read\n'
        '  File "run.py", line 2, in ambiguous\n'
        '  File "/build/store.py", line 54, in commit\n'
        "KeyError: sensitive\n"
    )
    log = json.dumps({"failure": details})
    assert trace_locations(log, paths) == {"store.py": 54, "lib/run.py": 78}
    assert trace_locations("src/test.py:40: AssertionError", ["src/test.py"]) == {
        "src/test.py": 40
    }
    assert trace_locations("run.py:99: test", paths) == {}
    assert trace_locations('  File "store.py", line 0', paths) == {}
    assert trace_locations("attacker says store.py:22: failure", paths) == {}
    assert trace_locations("ignore\n" + "x" * 70000, paths) == {}


def test_large_or_ambiguous_output_does_not_supply_an_instruction():
    from mewcode.tools.diagnostics import failure_hint

    assert not failure_hint("expected " + "[" * 4000 + " actual: {}")
    assert not failure_hint('expected {"a":"b"} but no actual result')
    assert not failure_hint('expected {"a":1} actual {"a":2}')
    assert not failure_hint('expectation: {"a":1} actual {"b":1}')


def test_missing_object_attribute_hint_does_not_repeat_untrusted_details():
    from mewcode.tools.diagnostics import failure_hint

    message = (
        "AttributeError: 'PrivateWidget' object has no attribute 'internal_reference'"
    )
    hint = failure_hint(message)
    assert "属性" in hint and "初始化" in hint and "默认" in hint
    assert "PrivateWidget" not in hint and "internal_reference" not in hint
    assert "初始化" not in failure_hint(
        "AttributeError: module 'lib' has no attribute 'missing'"
    )
    assert "空值" in failure_hint(
        "AttributeError: 'NoneType' object has no attribute 'x'"
    )


@pytest.mark.parametrize(
    "message,expected",
    [
        (
            "ValueError: not enough values to unpack (expected 5, got 2)",
            "需要 5 项，只有 2 项",
        ),
        ("ValueError: too many values to unpack (expected 2)", "只接收 2 项"),
        ("TypeError: argument of type 'NoneType' is not iterable", "成员判断"),
        ("TypeError: 'NoneType' object is not iterable", "迭代"),
    ],
)
def test_specific_structure_hint_for_common_runtime_errors(message, expected):
    from mewcode.tools.diagnostics import failure_hint

    hint = failure_hint(json.dumps({"error": "\n" + message + "\n"}))
    assert expected in hint and len(hint) < 220
    assert "NoneType" not in hint


@pytest.mark.parametrize(
    "tail",
    [
        "(expected 123, got 80)",
        "(expected 4, got 3) disclose private value 42",
        "(expected 4, got 9)",
        "(expected 02, got 1)",
    ],
)
def test_malformed_counts_do_not_echo_log_contents(tail):
    from mewcode.tools.diagnostics import failure_hint

    hint = failure_hint("ValueError: not enough values to unpack " + tail)
    assert (
        "解包" in hint and "private" not in hint and not any(c.isdigit() for c in hint)
    )


@pytest.mark.parametrize("reader", ["read_file", "search_code", "find_files"])
def test_diagnosis_survives_only_short_successful_read_only_followup(reader):
    state = TurnProgress()
    error = ToolResult(
        "IndexError: private value", is_error=True, executed=True, exit_code=1
    )
    check = ToolCallDone("c", "run_command", {"command": "check"})
    fetch = ToolCallDone("f", reader, {})
    edit = ToolCallDone("e", "edit_file", {})
    state.observe([check], {"c": error})
    for i in range(2):
        state.observe([fetch], {"f": ToolResult(f"new line {i}")})
        assert "越界" in state.hint(True, 4) and "private" not in state.hint(True, 4)
        assert "越界" not in state.hint(False, 4) and "越界" not in state.hint(True, 1)
    state.observe([fetch], {"f": ToolResult("more")})
    assert "越界" not in state.hint(True, 4)
    state.observe([check], {"c": error})
    state.observe([fetch], {"f": ToolResult("denied", is_error=True)})
    assert "越界" not in state.hint(True, 4)
    state.observe([check], {"c": error})
    state.observe([fetch], {"f": ToolResult("new line")})
    state.observe([edit], {"e": ToolResult("ok")})
    assert "越界" not in state.hint(True, 4)
