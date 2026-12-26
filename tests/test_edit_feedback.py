"""提交工具报告本次引入的 Python 问题，不执行模型生成的代码。"""

import pytest

from mewcode.tools import ToolContext, default_registry


async def test_new_undefined_name_is_reported_without_existing_identifiers(tmp_path):
    path = tmp_path / "helper.py"
    path.write_text("def f(amount):\n    return old_unknown(amount)\n", "utf-8")
    registry = default_registry()
    result = await registry.execute(
        ToolContext(tmp_path),
        "edit_file",
        {
            "path": "helper.py",
            "old_string": "old_unknown(amount)",
            "new_string": "data.get('qty') + old_unknown(amount)",
        },
    )
    assert not result.is_error
    assert "data" in result.content and "未定义" in result.content
    assert "old_unknown" not in result.content
    assert "data.get" in path.read_text("utf-8")


async def test_syntax_feedback_does_not_expose_or_run_the_file(tmp_path):
    ctx = ToolContext(tmp_path)
    tool = default_registry()
    result = await tool.execute(
        ctx,
        "write_file",
        {"path": "x.py", "content": "open('marker','w')\nif (private_value:\n    pass"},
    )
    assert not result.is_error
    assert "语法" in result.content and "2" in result.content
    assert "private_value" not in result.content
    assert not (tmp_path / "marker").exists()
    reply = await tool.execute(
        ctx,
        "write_file",
        {"path": "x.py", "content": "raise RuntimeError('must not run')\n"},
    )
    assert not reply.is_error and "静态检查" not in reply.content


@pytest.mark.parametrize(
    "content",
    [
        "import collections as c\nfrom sys import version\nx=c.Counter(version)\n",
        "def f(x):\n    def g(): return x\n    return [g()+n for n in range(2)]\n",
        "class A:\n    def example(self): return __file__, super(), self\n",
        "def f(): return g()\ndef g(): return 2\n",
        "from module import *\nuse_export()\n",
        "T: int\nasync def f(obj): return await obj(T)\n",
    ],
)
async def test_imports_closures_and_forward_declarations_are_not_false_positives(
    tmp_path, content
):
    result = await default_registry().execute(
        ToolContext(tmp_path), "write_file", {"path": "sample.py", "content": content}
    )
    assert "静态检查" not in result.content


async def test_non_python_and_oversized_files_do_not_enter_checker(tmp_path):
    from mewcode.tools.diagnostics import feedback

    assert not feedback(tmp_path / "text.txt", "if broken:", None, "if broken:")
    assert not feedback(tmp_path / "x.py", "*" * 400000, None, "*")
    assert not feedback(
        tmp_path / "private.py", "print(private_unknown)", b"print(1)", "1"
    )


@pytest.mark.parametrize(
    "args",
    ["self, flag=None", "self, *args, flag=None", "self, first, /, flag=None"],
)
def test_optional_initializer_feedback_only_names_new_member(tmp_path, args):
    from mewcode.tools.diagnostics import feedback

    original = (
        f"class PrivateType:\n    def __init__({args}):\n"
        "        if flag is not None:\n            self.unseen_field = flag\n"
    )
    inserted = "        if flag is not None:\n            self.enabled = flag\n"
    note = feedback(
        tmp_path / "item.py", original + inserted, original.encode(), inserted
    )
    assert "self.enabled" in note and "默认" in note and "可能" in note
    assert "PrivateType" not in note and "unseen_field" not in note
    assert "flag" not in note
    assert not feedback(
        tmp_path / "item.py", original + inserted, original.encode(), "# unrelated"
    )


@pytest.mark.parametrize(
    "prefix,default,extra,body",
    [
        ("class Item:", "    flag = None\n", "", ""),
        ("class Item:", "", "        self.flag = False\n", ""),
        ("class Item:", "", "", "        else:\n            self.flag = False\n"),
        ("class Item:", "", "", "        self.flag = None\n"),
        ("class Item(Parent):", "", "", ""),
        ("class Item:", "    def __getattr__(self, name): return None\n", "", ""),
        ("class Item:", "", "", "        setattr(self, 'flag', False)\n"),
    ],
)
def test_optional_attribute_with_default_or_dynamic_provider_is_not_reported(
    tmp_path, prefix, default, extra, body
):
    from mewcode.tools.diagnostics import feedback

    source = (
        prefix
        + "\n"
        + default
        + "    def __init__(self, flag=None):\n"
        + extra
        + "        if flag is not None:\n            self.flag = flag\n"
        + body
    )
    assert "self.flag" not in feedback(tmp_path / "item.py", source, b"", source)


def test_only_warn_for_new_explicit_optional_assignment(tmp_path):
    from mewcode.tools.diagnostics import feedback

    source = (
        "class Job:\n    def __init__(self, flag=None):\n"
        "        if flag is not None:\n            self.enabled = flag\n"
    )
    note = feedback(tmp_path / "m.py", source + "\n", source.encode(), source)
    assert not note
    for alternative in (
        source.replace("flag=None", "flag"),
        source.replace("flag=None", "flag=True"),
        source.replace("flag is not None", "ready"),
        source.replace("self.enabled = flag", "self.enabled = 3"),
    ):
        assert "self.enabled" not in feedback(
            tmp_path / "m.py", alternative, b"", alternative
        )
