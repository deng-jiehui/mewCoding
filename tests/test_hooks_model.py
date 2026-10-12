"""Hook 模型与条件测试：YAML 加载校验矩阵 + 条件求值矩阵。"""

import pytest

from mewcode.hooks import compile_if, load_files
from mewcode.hooks.cond import CondError, compile_atom


def _yaml(body):
    return f"hooks:\n{body}"


def _rule(event="tool_pre", if_="", action="      type: command\n      run: x"):
    return (
        f"  - event: {event}\n"
        + (f"    if:\n{if_}" if if_ else "")
        + f"    action:\n{action}\n"
    )


def _write(tmp_path, name, content):
    p = tmp_path / name
    p.write_text(content, encoding="utf-8")
    return p


class TestLoad:
    def test_basic(self, tmp_path):
        p = _write(tmp_path, "h.yaml", _yaml(_rule()))
        rules, warns = load_files([p])
        assert len(rules) == 1 and rules[0].event == "tool_pre"
        assert not warns

    def test_no_files(self, tmp_path):
        rules, warns = load_files([tmp_path / "a", tmp_path / "b"])
        assert rules == [] and warns == []

    def test_empty_hooks_key(self, tmp_path):
        p = _write(tmp_path, "h.yaml", "hooks:\n")
        rules, warns = load_files([p])
        assert rules == [] and warns == []

    def test_bad_event(self, tmp_path):
        p = _write(tmp_path, "h.yaml", _yaml(_rule(event="nope")))
        rules, warns = load_files([p])
        assert not rules and "event 非法" in warns[0]

    def test_bad_action_type(self, tmp_path):
        p = _write(tmp_path, "h.yaml", _yaml(_rule(
            action="      type: fly\n    run: x")))
        rules, warns = load_files([p])
        assert not rules and "type 非法" in warns[0]

    def test_missing_required(self, tmp_path):
        p = _write(tmp_path, "h.yaml", _yaml(_rule(
            action="      type: command")))
        rules, warns = load_files([p])
        assert not rules and "run" in warns[0]

    def test_all_any_mixed(self, tmp_path):
        p = _write(tmp_path, "h.yaml", _yaml(_rule(
            if_="      all: [tool(x)]\n      any: [tool(y)]\n")))
        rules, warns = load_files([p])
        assert not rules and "混用" in warns[0]

    def test_async_on_tool_pre(self, tmp_path):
        p = _write(tmp_path, "h.yaml", _yaml(_rule(
            action="      type: command\n      run: x\n      async: true")))
        rules, warns = load_files([p])
        assert not rules and "async" in warns[0]

    def test_async_on_other_ok(self, tmp_path):
        p = _write(tmp_path, "h.yaml", _yaml(_rule(
            event="user_message",
            action="      type: command\n      run: x\n      async: true")))
        rules, warns = load_files([p])
        assert len(rules) == 1

    def test_bad_atom_skips_rule(self, tmp_path):
        p = _write(tmp_path, "h.yaml", _yaml(_rule(
            if_="      all: [bogus(x)]\n")))
        rules, warns = load_files([p])
        assert not rules and warns

    def test_good_and_bad_coexist(self, tmp_path):
        p = _write(tmp_path, "h.yaml", _yaml(
            _rule() + _rule(event="bogus")))
        rules, warns = load_files([p])
        assert len(rules) == 1 and len(warns) == 1

    def test_yaml_broken_first_load(self, tmp_path):
        p = _write(tmp_path, "h.yaml", "hooks: [unclosed")
        rules, warns = load_files([p])
        assert rules == [] and "解析失败" in warns[0]

    def test_last_good_kept_on_break(self, tmp_path):
        p = _write(tmp_path, "h.yaml", _yaml(_rule()))
        rules1, _ = load_files([p])
        assert len(rules1) == 1
        p.write_text("hooks: [broken", encoding="utf-8")
        rules2, warns = load_files([p])
        # 上次成功版回退：规则仍在
        assert len(rules2) == 1 and rules2[0].event == "tool_pre"
        assert "沿用上次版本" in warns[0]

    def test_layers_merge(self, tmp_path):
        a = _write(tmp_path, "a.yaml", _yaml(_rule()))
        b = _write(tmp_path, "b.yaml", _yaml(_rule(event="user_message")))
        rules, _ = load_files([a, b])
        assert {r.event for r in rules} == {"tool_pre", "user_message"}


class TestAtoms:
    def test_tool_fnmatch(self):
        a = compile_atom("tool(run_*)")
        assert a.eval({"tool": "run_command"})
        assert not a.eval({"tool": "read_file"})

    def test_arg_fnmatch(self):
        a = compile_atom("arg(*rm *)")
        assert a.eval({"arg": "ls rm x"})
        assert not a.eval({"arg": "ls"})

    def test_arg_path_glob(self):
        a = compile_atom("arg:path(**/*.py)")
        assert a.eval({"arg": "src/x/y.py"})
        assert not a.eval({"arg": "src/x.md"})
        a2 = compile_atom("arg:path(src/*.py)")
        assert not a2.eval({"arg": "src/deep/x.py"})

    def test_arg_re(self):
        a = compile_atom("arg:re(^git\\s+push)")
        assert a.eval({"arg": "git push origin"})
        assert not a.eval({"arg": "git status"})

    def test_text(self):
        a = compile_atom("text(*密码*)")
        assert a.eval({"text": "这里有密码"})
        a2 = compile_atom("text:re(\\d{6})")
        assert a2.eval({"text": "code 123456"})

    def test_negate(self):
        a = compile_atom("!arg(*rm *)")
        assert a.eval({"arg": "ls"})
        assert not a.eval({"arg": "rm x"})

    def test_missing_field_false(self):
        a = compile_atom("tool(x)")
        assert not a.eval({"text": "hi"})
        a_neg = compile_atom("!tool(x)")
        assert a_neg.eval({"text": "hi"})  # 字段缺 → False → 反向 True

    def test_syntax_errors(self):
        for bad in ("tool", "tool()", "(x)", "bad((x))", "bogus(x)"):
            with pytest.raises(CondError):
                compile_atom(bad)

    def test_bad_regex(self):
        with pytest.raises(CondError):
            compile_atom("arg:re([unclosed)")


class TestCond:
    def test_always_true_no_if(self):
        c = compile_if(None)
        assert c.eval({}) and c.eval({"tool": "x"})

    def test_all(self):
        c = compile_if({"all": ["tool(run_*)", "arg(*-rf*)"]})
        assert c.eval({"tool": "run_command", "arg": "rm -rf"})
        assert not c.eval({"tool": "run_command", "arg": "ls"})

    def test_any(self):
        c = compile_if({"any": ["tool(a)", "tool(b)"]})
        assert c.eval({"tool": "b"})
        assert not c.eval({"tool": "c"})

    def test_bad_if_shape(self):
        for bad in ("x", {"all": "x"}, {"foo": []}):
            with pytest.raises(CondError):
                compile_if(bad)
