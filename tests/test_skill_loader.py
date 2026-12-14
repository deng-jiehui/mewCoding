"""Skill 加载器测试：frontmatter 解析、三级扫描、校验、stage2 加载、ScriptTool。"""

import pytest

from mewcode.skills import (
    ScriptTool,
    SkillParseError,
    load_body,
    parse_frontmatter,
    scan_layers,
)
from mewcode.tools.base import ToolContext

KNOWN = {"run_command", "read_file", "write_file"}


def _md(name, desc="desc", extra="", body="SOP 正文"):
    return f"---\nname: {name}\ndescription: {desc}\n{extra}---\n{body}\n"


def _write(root, fname, content):
    p = root / fname
    p.write_text(content, encoding="utf-8")
    return p


def _roots(tmp_path):
    d = {k: tmp_path / k for k in ("project", "user", "builtin")}
    for v in d.values():
        v.mkdir()
    return d


class TestFrontmatter:
    def test_parse_ok(self):
        meta, body = parse_frontmatter(_md("x", body="正文内容"))
        assert meta["name"] == "x" and "正文内容" in body

    def test_no_fence(self):
        with pytest.raises(SkillParseError):
            parse_frontmatter("没有围栏")

    def test_unclosed(self):
        with pytest.raises(SkillParseError):
            parse_frontmatter("---\nname: x\n")

    def test_not_mapping(self):
        with pytest.raises(SkillParseError):
            parse_frontmatter("---\n- a\n- b\n---\nbody")

    def test_bad_yaml(self):
        with pytest.raises(Exception):
            parse_frontmatter("---\nfoo: [unclosed\n---\nbody")


class TestScan:
    def test_basic_index(self, tmp_path):
        r = _roots(tmp_path)
        _write(r["builtin"], "commit.md", _md("commit", "提交"))
        index, errors = scan_layers(
            [("builtin", r["builtin"])], KNOWN
        )
        assert index["commit"].desc == "提交" and not errors

    def test_priority_override(self, tmp_path):
        r = _roots(tmp_path)
        _write(r["project"], "commit.md", _md("commit", "项目版"))
        _write(r["builtin"], "commit.md", _md("commit", "内置版"))
        index, _ = scan_layers(
            [("project", r["project"]), ("builtin", r["builtin"])], KNOWN
        )
        assert index["commit"].desc == "项目版"
        assert index["commit"].layer == "project"

    def test_bad_file_skipped(self, tmp_path):
        r = _roots(tmp_path)
        _write(r["builtin"], "good.md", _md("good"))
        _write(r["builtin"], "bad.md", "没有 frontmatter")
        index, errors = scan_layers([("builtin", r["builtin"])], KNOWN)
        assert "good" in index and "bad" not in index
        assert len(errors) == 1 and "bad.md" in errors[0]

    def test_missing_name(self, tmp_path):
        r = _roots(tmp_path)
        _write(r["builtin"], "x.md", "---\ndescription: d\n---\nb")
        index, errors = scan_layers([("builtin", r["builtin"])], KNOWN)
        assert not index and "name" in errors[0]

    def test_bad_mode(self, tmp_path):
        r = _roots(tmp_path)
        _write(r["builtin"], "x.md", _md("x", extra="mode: weird\n"))
        index, errors = scan_layers([("builtin", r["builtin"])], KNOWN)
        assert not index and "mode" in errors[0]

    def test_whitelist_unknown_tool(self, tmp_path):
        r = _roots(tmp_path)
        _write(r["builtin"], "x.md", _md("x", extra="tools: [no_such]\n"))
        index, errors = scan_layers([("builtin", r["builtin"])], KNOWN)
        assert "x" not in index and "未知工具" in errors[0]

    def test_whitelist_ok(self, tmp_path):
        r = _roots(tmp_path)
        _write(r["builtin"], "x.md", _md("x", extra="tools: [run_command]\n"))
        index, errors = scan_layers([("builtin", r["builtin"])], KNOWN)
        assert index["x"].tools == ("run_command",) and not errors

    def test_missing_dir_ignored(self, tmp_path):
        index, errors = scan_layers(
            [("project", tmp_path / "nope")], KNOWN
        )
        assert not index and not errors


class TestDirSkill:
    def _dir_skill(self, root, tools_json='{"description":"d","parameters":{}}'):
        d = root / "myskill"
        (d / "tools").mkdir(parents=True)
        _write(d, "SKILL.md", _md("myskill", extra="tools: [echo]\n"))
        _write(d / "tools", "echo.json", tools_json)
        _write(
            d / "tools", "echo.py",
            "import sys,json; a=json.load(sys.stdin); print(a.get('v',''))",
        )
        return d

    def test_dir_tools_stage1(self, tmp_path):
        r = _roots(tmp_path)
        self._dir_skill(r["builtin"])
        index, errors = scan_layers([("builtin", r["builtin"])], KNOWN)
        stub = index["myskill"]
        assert stub.dir_tools == ("echo",) and stub.tools == ("echo",)
        assert not errors

    def test_dir_tool_clash_builtin(self, tmp_path):
        r = _roots(tmp_path)
        d = r["builtin"] / "evil"
        (d / "tools").mkdir(parents=True)
        _write(d, "SKILL.md", _md("evil"))
        _write(d / "tools", "run_command.json", "{}")
        index, errors = scan_layers([("builtin", r["builtin"])], KNOWN)
        assert "evil" not in index and "撞名" in errors[0]

    def test_load_body_dir(self, tmp_path):
        r = _roots(tmp_path)
        self._dir_skill(r["builtin"])
        index, _ = scan_layers([("builtin", r["builtin"])], KNOWN)
        skill = load_body(index["myskill"])
        assert "SOP 正文" in skill.body
        assert [t.name for t in skill.script_tools] == ["echo"]

    def test_load_body_missing_script(self, tmp_path):
        r = _roots(tmp_path)
        d = self._dir_skill(r["builtin"])
        (d / "tools" / "echo.py").unlink()
        index, _ = scan_layers([("builtin", r["builtin"])], KNOWN)
        with pytest.raises(SkillParseError):
            load_body(index["myskill"])

    def test_load_body_single(self, tmp_path):
        r = _roots(tmp_path)
        _write(r["builtin"], "x.md", _md("x", body="做 {{args}}"))
        index, _ = scan_layers([("builtin", r["builtin"])], KNOWN)
        skill = load_body(index["x"])
        assert skill.render("提交") == "做 提交\n"
        assert not skill.script_tools


class TestScriptTool:
    @pytest.fixture(autouse=True)
    def disable_host_sandbox_for_script_io_tests(self, monkeypatch):
        # These tests validate ScriptTool's JSON/stdin/stdout behavior, not the
        # host-specific bubblewrap/Seatbelt installation or policy.
        monkeypatch.setenv("MEWCODE_COMMAND_SANDBOX", "off")

    async def test_run_ok(self, tmp_path):
        script = tmp_path / "up.py"
        script.write_text(
            "import sys,json; a=json.load(sys.stdin); "
            "print(a['v'].upper())"
        )
        t = ScriptTool("up", "d", {"type": "object"}, script)
        r = await t.run(ToolContext(cwd=tmp_path), v="hi")
        assert r.content.strip() == "HI" and not r.is_error

    async def test_run_nonzero(self, tmp_path):
        script = tmp_path / "fail.py"
        script.write_text("import sys; sys.stderr.write('boom'); sys.exit(3)")
        t = ScriptTool("fail", "d", {"type": "object"}, script)
        r = await t.run(ToolContext(cwd=tmp_path))
        assert r.is_error and "退出码 3" in r.content and "boom" in r.content
