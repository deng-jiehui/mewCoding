"""规则引擎单测：解析、匹配、分层优先级。"""

import pytest

from mewcode.permission.rules import Rule, RuleSet, RuleSyntaxError


class TestParse:
    def test_ok(self):
        r = Rule.parse("allow", "run_command(git *)", "user")
        assert r.verdict == "allow" and r.tool == "run_command"
        assert r.pattern == "git *" and r.source == "user"

    def test_bad_syntax(self):
        with pytest.raises(RuleSyntaxError):
            Rule.parse("allow", "no-parens", "user")
        with pytest.raises(RuleSyntaxError):
            Rule.parse("maybe", "t(*)", "user")


class TestMatch:
    def test_command_glob(self):
        r = Rule.parse("allow", "run_command(git *)", "")
        assert r.matches("run_command", "git status")
        assert r.matches("run_command", "git commit -m 'a/b'")  # * 跨字符含 /
        assert not r.matches("run_command", "npm run")
        assert not r.matches("read_file", "git status")

    def test_path_glob_segment_aware(self):
        r = Rule.parse("allow", "edit_file(src/**)", "")
        # ** 跨目录；* 不跨目录
        assert r.matches("edit_file", "src/a/b/c.py", path_style=True)
        r2 = Rule.parse("allow", "edit_file(src/*.py)", "")
        assert r2.matches("edit_file", "src/x.py", path_style=True)
        assert not r2.matches("edit_file", "src/a/x.py", path_style=True)

    def test_backslash_normalized(self):
        r = Rule.parse("allow", "edit_file(src/**)", "")
        assert r.matches("edit_file", "src\\a\\b.py", path_style=True)

    def test_star_pattern_matches_any(self):
        r = Rule.parse("deny", "run_command(*)", "")
        assert r.matches("run_command", "anything")
        r2 = Rule.parse("allow", "some_tool(*)", "")
        assert r2.matches("some_tool", None)

    def test_none_arg_needs_star(self):
        r = Rule.parse("allow", "read_file(**)", "")
        assert not r.matches("read_file", None)


class TestRuleSet:
    def _rs(self):
        rs = RuleSet()
        rs.load_file  # noqa
        return rs

    def test_tier_priority(self, tmp_path):
        # 用户层 allow git *；本地层 deny git push *
        rs = RuleSet()
        user_f = tmp_path / "user.yaml"
        user_f.write_text('rules:\n  - allow: "run_command(git *)"\n', "utf-8")
        local_f = tmp_path / "local.yaml"
        local_f.write_text('rules:\n  - deny: "run_command(git push *)"\n', "utf-8")
        assert rs.load_file(local_f, "local") == []
        assert rs.load_file(user_f, "user") == []

        v = rs.decide("run_command", "git push origin main")
        assert v and v[0] == "deny" and "local" in v[1]
        v2 = rs.decide("run_command", "git status")
        assert v2 and v2[0] == "allow" and "user" in v2[1]

    def test_session_beats_all(self, tmp_path):
        rs = RuleSet()
        proj = tmp_path / "p.yaml"
        proj.write_text('rules:\n  - allow: "run_command(git *)"\n', "utf-8")
        rs.load_file(proj, "project")
        rs.add_session(Rule("deny", "run_command", "git status", "session"))
        v = rs.decide("run_command", "git status")
        assert v and v[0] == "deny" and "session" in v[1]

    def test_first_match_in_tier(self, tmp_path):
        rs = RuleSet()
        f = tmp_path / "u.yaml"
        f.write_text(
            'rules:\n'
            '  - deny: "run_command(git *)"\n'
            '  - allow: "run_command(git *)"\n',
            "utf-8",
        )
        rs.load_file(f, "user")
        v = rs.decide("run_command", "git log")
        assert v and v[0] == "deny"

    def test_no_hit_returns_none(self):
        assert RuleSet().decide("x", "y") is None

    def test_bad_yaml_warns_not_raise(self, tmp_path):
        rs = RuleSet()
        bad = tmp_path / "bad.yaml"
        bad.write_text("rules: [{{{", "utf-8")
        warns = rs.load_file(bad, "user")
        assert warns and "YAML" in warns[0]

    def test_bad_rule_warns_rest_ok(self, tmp_path):
        rs = RuleSet()
        f = tmp_path / "u.yaml"
        f.write_text(
            'rules:\n  - bad-entry\n  - allow: "read_file(**)"\n', "utf-8"
        )
        warns = rs.load_file(f, "user")
        assert len(warns) == 1
        v = rs.decide("read_file", "a.py")
        assert v and v[0] == "allow"
