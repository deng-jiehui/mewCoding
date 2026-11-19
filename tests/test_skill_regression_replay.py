"""用既有命令工具重放开发样例，不依赖模型或新增比较接口。"""

from pathlib import Path
import shutil
import sys

from mewcode.tools.base import ToolContext
from mewcode.tools.command import RunCommandTool
from mewcode.tools.registry import ToolRegistry


FIXTURE = Path(__file__).parent / "fixtures/skills/regression_fix"
COMMAND = (
    f'"{sys.executable}" -B -X utf8 -m unittest discover '
    "-s . -p check_request_options.py -v"
)
ALIAS_MAPPING = (
    '    if "timeout" in options:\n'
    '        if "request_timeout" in options:\n'
    '            raise TypeError("不能同时传入 timeout 和 request_timeout")\n'
    '        options["request_timeout"] = options.pop("timeout")\n'
)


def copy_case(tmp_path):
    """只修改临时副本，确保每次重放从同一个缺陷开始。"""
    directory = tmp_path / "修复 replay"
    directory.mkdir()
    for name in ("request_options.py", "check_request_options.py"):
        shutil.copyfile(FIXTURE / name, directory / name)
    return directory


def alias_candidate(source):
    """固定开发案例的候选修改，不用于自动修复真实项目。"""
    return source.replace(
        '    request_timeout = options.pop("request_timeout", 30)',
        ALIAS_MAPPING
        + '    request_timeout = options.pop("request_timeout", 30)',
        1,
    )


async def run_checks(directory, command=COMMAND):
    registry = ToolRegistry()
    registry.register(RunCommandTool())
    return await registry.execute(
        ToolContext(cwd=directory), "run_command",
        {"command": command, "timeout": 10},
    )


async def test_same_checks_reproduce_then_verify_alias_fix(tmp_path):
    directory = copy_case(tmp_path)
    product = directory / "request_options.py"
    checks = directory / "check_request_options.py"
    original = product.read_text(encoding="utf-8")
    original_checks = checks.read_bytes()

    before = await run_checks(directory)
    assert not before.is_error and before.exit_code == 1
    assert "Ran 6 tests" in before.content
    assert "FAILED (errors=2)" in before.content
    assert "TypeError" in before.content

    product.write_text(alias_candidate(original), encoding="utf-8")
    after = await run_checks(directory)
    assert not after.is_error and after.exit_code == 0
    assert "Ran 6 tests" in after.content and "OK" in after.content
    assert checks.read_bytes() == original_checks
    assert (FIXTURE / "request_options.py").read_text(
        encoding="utf-8",
    ) == original


async def test_alias_fix_still_exposes_unknown_parameter_regression(tmp_path):
    directory = copy_case(tmp_path)
    product = directory / "request_options.py"
    candidate = alias_candidate(product.read_text(encoding="utf-8"))
    candidate = candidate.replace(
        '    if options:\n'
        '        raise TypeError("不支持的参数: " + ", ".join(sorted(options)))\n',
        "",
    )
    product.write_text(candidate, encoding="utf-8")

    result = await run_checks(directory)
    assert not result.is_error and result.exit_code == 1
    assert "FAILED (failures=1)" in result.content
    for name in ("test_old_alias", "test_zero_alias"):
        assert any(
            line.startswith(name + " (") and line.endswith(" ... ok")
            for line in result.content.splitlines()
        )
    assert "test_unknown_parameter" in result.content
    assert "TypeError not raised" in result.content


async def test_missing_check_module_never_reaches_target_assertions(tmp_path):
    directory = copy_case(tmp_path)
    command = (
        f'"{sys.executable}" -B -X utf8 -m unittest missing_replay_check -v'
    )
    result = await run_checks(directory, command)
    assert not result.is_error and result.exit_code == 1
    assert "ModuleNotFoundError" in result.content
    assert "test_old_alias" not in result.content
    assert "Ran 1 test" in result.content
