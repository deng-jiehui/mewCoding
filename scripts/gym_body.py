"""Compact, single-function tool for the isolated train-only feedback pilot."""

import ast
from dataclasses import dataclass
from textwrap import dedent, indent

from scripts.eval_bfcl_protocol import decode

TOOL = {
    "name": "replace_body",
    "description": "仅替换所示函数的实现。文件、函数签名和文档字符串由工具固定并保留。",
    "parameters": {
        "type": "object", "additionalProperties": False, "required": ["body"],
        "properties": {"body": {"type": "string", "description":
            "完整的新函数体，包含 return。不要输出 def、文档字符串、原文、路径或代码围栏。"}},
    },
}


@dataclass(frozen=True)
class Body:
    path: str
    prefix: str

    @classmethod
    def bind(cls, path, original, header, *, require_docstring=True):
        """Bind only the final, already identified function in the trusted base file."""
        last = ast.parse(original).body[-1]
        lines = original.splitlines(keepends=True)
        if (not isinstance(last, ast.FunctionDef) or original.count(header) != 1
                or lines[last.lineno-1].rstrip() != header or last.end_lineno != len(lines)):
            raise ValueError("Expected a single final function")
        index = int(ast.get_docstring(last, clean=False) is not None)
        if (require_docstring and not index) or len(last.body) <= index:
            raise ValueError("Missing required docstring or implementation")
        return cls(path, "".join(lines[:last.body[index].lineno-1]))

    def translate(self, source, text):
        """Only the validated fixture supplies path and preimage, including on retries."""
        calls = decode(text, TOOL)
        if len(calls) != 1 or set(calls[0][TOOL["name"]]) != {"body"}:
            return ""
        raw = calls[0][TOOL["name"]]["body"]
        if not raw.strip() or any(s in raw for s in ("<tool_call", "</tool_call", "<parameter=",
                                                      "</parameter>", "<function=", "</function>", "```")):
            return ""
        if not source.startswith(self.prefix):
            return ""
        old = source[len(self.prefix):]
        new = indent(dedent(raw.strip("\n")).rstrip(), "    ") + "\n"
        if not old.strip() or source.count(old) != 1:
            return ""
        return ("<tool_call>\n<function=edit_file>\n"
                f"<parameter=path>\n{self.path}\n</parameter>\n"
                f"<parameter=old_string>\n{old}\n</parameter>\n"
                f"<parameter=new_string>\n{new}\n</parameter>\n"
                "</function>\n</tool_call>")

    def render(self, tok, instruction, visible, previous):
        messages = [
            {"role": "system", "content": "已读取以下函数。最多两轮，每轮只调用一次 replace_body，完成后只回复 DONE。"},
            {"role": "user", "content": instruction + "\n工作区当前内容如下。\n"
             + self.path + "\n```python\n" + visible + "```"},
        ]
        if previous:
            messages += [{"role": "assistant", "content": previous[0]},
                         {"role": "user", "content": "工具反馈：" + previous[1]}]
        return tok.apply_chat_template(messages, tools=[dict(type="function", function=TOOL)],
                                       tokenize=False, add_generation_prompt=True, enable_thinking=False)
