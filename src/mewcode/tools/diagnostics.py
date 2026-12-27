"""在文件写入后给出有界的语法和作用域提示，绝不导入或执行工作区代码。"""

from __future__ import annotations

import ast
import builtins
import json
import re
import symtable
import sys
import warnings
from dataclasses import dataclass
from pathlib import Path

from mewcode.tools.class_boundaries import guard_classes

_MAX_CHARS = 96 * 1024
_BUILTINS = set(dir(builtins)) | {
    "__file__",
    "__cached__",
    "__path__",
    "__annotations__",
    "__builtins__",
    "__class__",
}
_DYNAMIC = re.compile(r"\bimport\s+\*|\b(?:exec|globals)\s*\(")


def _free_names(source: str) -> set[str]:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        table = symtable.symtable(source, "<workspace>", "exec")
    if _DYNAMIC.search(source):
        return set()
    defined = _BUILTINS.copy()
    used = set()
    stack = [table]
    while stack:
        scope = stack.pop()
        stack.extend(scope.get_children())
        for symbol in scope.get_symbols():
            if not symbol.is_global():
                continue
            if symbol.is_referenced():
                used.add(symbol.get_name())
            if symbol.is_assigned() or symbol.is_imported() or symbol.is_annotated():
                defined.add(symbol.get_name())
    return used - defined


def guard_imports(original: bytes, source: str) -> None:
    """小型可信任务中，检查整文件、原文和行号替换是否丢失仍被引用的导入。"""
    if max(len(original), len(source)) > _MAX_CHARS or b"import" not in original:
        return
    try:
        before = original.decode("utf-8")
        if _DYNAMIC.search(before) or _DYNAMIC.search(source):
            return
        if sum(c in "+-*/~^@&|%<>()[]{}:" for c in before + source) > 8192:
            return
        missing = _free_names(source)
        if not missing:
            return
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            imported = {
                alias.asname or alias.name.split(".", 1)[0]
                for node in ast.parse(before).body
                if isinstance(node, (ast.Import, ast.ImportFrom))
                if getattr(node, "module", None) != "__future__"
                for alias in node.names
            }
    except (
        SyntaxError,
        ValueError,
        RecursionError,
        OverflowError,
        MemoryError,
        SystemError,
    ):
        return
    if missing & imported:
        raise ValueError(
            "文件预检未写入。替换移除了仍在使用的导入，部分名称将无法解析。"
            "原文件未变。保留所需的 import，或同时改掉对应引用。"
        )


@dataclass(frozen=True)
class ModuleLinks:
    """只为紧邻的两次改动比较导入方向，不保留源代码。"""

    path: Path
    imports: dict[str, set[str]]
    functions: set[str]
    unresolved_calls: set[str]

    def reverses(self, previous: ModuleLinks | None) -> bool:
        if (
            not previous
            or self.path.parent != previous.path.parent
            or self.path == previous.path
        ):
            return False
        imported = previous.imports.get(self.path.stem, set())
        requested = self.unresolved_calls | self.imports.get(previous.path.stem, set())
        return bool(imported & self.functions and requested & previous.functions)


def module_links(tool: str, args: dict) -> ModuleLinks | None:
    """只分析模型自己提交的短模块开头。同目录、无通配符的顶层导入才作为线索。"""
    if not isinstance(args, dict):
        return None
    if tool == "edit_file" and args.get("start_line") == 1:
        code = args.get("new_string")
    elif tool == "write_file":
        code = args.get("content")
    else:
        return None
    name = args.get("path")
    if not isinstance(name, str) or not re.fullmatch(r"(?:\w+[/\\])*\w+\.py", name):
        return None
    if (
        not isinstance(code, str)
        or len(code) > 8192
        or "def " not in code
        or _DYNAMIC.search(code)
    ):
        return None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(code)
            missing = _free_names(code)
        imports: dict[str, set[str]] = {}
        functions = set()
        for node in tree.body:
            if isinstance(node, ast.ImportFrom) and node.module and node.level <= 1:
                imports.setdefault(node.module, set()).update(
                    a.name for a in node.names
                )
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                functions.add(node.name)
        unresolved = {
            call.func.id
            for call in ast.walk(tree)
            if isinstance(call, ast.Call)
            and isinstance(call.func, ast.Name)
            and call.func.id in missing
        }
        return ModuleLinks(Path(name), imports, functions, unresolved)
    except (
        SyntaxError,
        ValueError,
        RecursionError,
        OverflowError,
        MemoryError,
        SystemError,
    ):
        return None


def _simple_classes(tree: ast.Module) -> dict[str, ast.ClassDef]:
    """只在无继承和动态属性钩子的普通类上判断明显的接口丢失。"""
    classes = {}
    repeated, seen = set(), set()
    for cls in tree.body:
        if not isinstance(cls, ast.ClassDef):
            continue
        if cls.name in seen:
            repeated.add(cls.name)
        seen.add(cls.name)
        if cls.bases or cls.keywords or cls.decorator_list:
            continue
        names = {s.name for s in cls.body if isinstance(s, ast.FunctionDef)}
        if names & {"__getattr__", "__getattribute__", "__setattr__", "__new__"}:
            continue
        classes[cls.name] = cls
    return {key: cls for key, cls in classes.items() if key not in repeated}


def _removed_callee(before, after, first: int, last: int) -> bool:
    """只找被本次替换完整移除、在保留的兄弟方法中仍被直接调用的定义。"""
    current = _simple_classes(after)
    for name, cls in _simple_classes(before).items():
        if name not in current:
            continue
        gone = {
            s.name
            for s in cls.body
            if isinstance(s, ast.FunctionDef)
            and s.end_lineno
            and first <= s.lineno <= s.end_lineno <= last
        }
        if not gone:
            continue
        gone.difference_update(
            n.attr
            for n in ast.walk(current[name])
            if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Store)
        )
        for item in current[name].body:
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                gone.discard(item.name)
            else:
                gone.difference_update(
                    n.id for n in ast.walk(item) if isinstance(n, ast.Name)
                )
        for method in cls.body:
            if (
                not isinstance(method, ast.FunctionDef)
                or not method.end_lineno
                or not (method.end_lineno < first or method.lineno > last)
            ):
                continue
            for node in ast.walk(method):
                match node:
                    case ast.Call(
                        func=ast.Attribute(value=ast.Name(id="self"), attr=target)
                    ) if target in gone:
                        return True
    return False


def _uses_unset_option(before, after, first: int, last: int) -> bool:
    """可选参数只在非空时写入，另一方法却直接测试同名属性是否为空。"""
    changes = _conditional_members(after) - _conditional_members(before)
    if not changes:
        return False
    current = _simple_classes(after)
    for name, member in changes:
        if name not in current:
            continue
        cls = current[name]
        methods = [s for s in cls.body if isinstance(s, ast.FunctionDef)]
        init = next(f for f in methods if f.name == "__init__")
        if not (first <= init.lineno <= last):
            continue
        # 其他初始化路径、提前验证参数及动态属性访问均留给测试判断。
        if any(
            isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and isinstance(n.func.value, ast.Name)
            and n.func.value.id == "self"
            for n in ast.walk(init)
        ):
            continue
        if sum(isinstance(n, ast.Name) and n.id == member for n in ast.walk(init)) != 2:
            continue
        writes = [
            node
            for node in ast.walk(cls)
            if isinstance(node, ast.Attribute)
            and node.attr == member
            and isinstance(node.ctx, ast.Store)
        ]
        if len(writes) != 1 or not first <= writes[0].lineno <= last:
            continue
        for method in methods:
            if (
                method is init
                or method.decorator_list
                or not first <= method.lineno <= last
            ):
                continue
            if any(
                isinstance(node, ast.Name)
                and node.id in {"hasattr", "getattr", "setattr"}
                for node in ast.walk(method)
            ):
                continue
            for stmt in method.body:
                match stmt:
                    case ast.If(
                        test=ast.Compare(
                            left=ast.Attribute(value=ast.Name(id="self"), attr=field),
                            ops=[ast.Is() | ast.IsNot()],
                            comparators=[ast.Constant(value=None)],
                        )
                    ) if field == member and stmt.lineno <= last:
                        return True
    return False


def guard_method_edit(original: bytes, source: str, first: int, last: int) -> None:
    """本机可信修改任务中，保护被替换跨越的方法边界与原有调用方。"""
    guard_classes(original, source, first, last)
    if len(original) > _MAX_CHARS or len(source) > _MAX_CHARS:
        return
    try:
        before = original.decode("utf-8")
        if _DYNAMIC.search(before) or _DYNAMIC.search(source):
            return
        if re.search(r"[\v\f\x1c-\x1e\x85\u2028\u2029]", before + source):
            return
        old = before.splitlines()
        if not any(
            re.match(r"\s*(?:async\s+)?def\s+", row) for row in old[first - 1 : last]
        ):
            return
        if sum(c in "+-*/~^@&|%<>()[]{}:" for c in before + source) > 8192:
            return
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(before)
            tails = [
                node.end_lineno
                for node in ast.walk(tree)
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.end_lineno
                and first <= node.lineno <= last < node.end_lineno
            ]
            shift = len(source.splitlines()) - len(old)
            updated = ast.parse(source)
            unset = "is not None" in source and _uses_unset_option(
                tree, updated, first, last + shift
            )
            missing = _free_names(source) - _free_names(before)
            removed = missing and _removed_callee(tree, updated, first, last)
            end = max(tails, default=last)
            broken = missing and any(
                isinstance(node, ast.Name)
                and isinstance(node.ctx, ast.Load)
                and node.id in missing
                and last < node.lineno - shift <= end
                for node in ast.walk(updated)
            )
    except (
        SyntaxError,
        ValueError,
        RecursionError,
        OverflowError,
        MemoryError,
        SystemError,
    ):
        return
    if unset:
        raise ValueError(
            "文件预检未写入。可选参数为 None 时属性没有初始化，另一个方法却直接读取它。"
            "原文件未变。请检查无参调用，为省略参数的路径提供默认值或安全读取属性。"
        )
    if removed:
        raise ValueError(
            "文件预检未写入。替换删除了仍被其他方法调用的定义，同时引入未定义引用。"
            "原文件未变。请缩小替换范围，保留调用方所需的方法并核对局部变量。"
        )
    if broken:
        raise ValueError(
            "文件预检未写入。替换跨入了未完整覆盖的函数，保留的函数体出现新的未定义引用。"
            "原文件未变。请在下一定义或装饰器之前结束替换，或先读取并处理完整函数。"
        )


def _optional_assignments(init: ast.FunctionDef) -> set[str]:
    """仅识别默认值为 None 的同名参数直接赋值，不推断复杂控制流。"""
    args = init.args
    positional = args.posonlyargs + args.args
    if not positional or positional[0].arg != "self" or init.decorator_list:
        return set()
    arg_pairs = zip(positional[len(positional) - len(args.defaults) :], args.defaults)
    optional = {
        param.arg
        for param, default in [*arg_pairs, *zip(args.kwonlyargs, args.kw_defaults)]
        if isinstance(default, ast.Constant) and default.value is None
    }
    if not optional:
        return set()
    always, guarded = set(), set()
    for stmt in init.body:
        match stmt:
            case ast.Assign(
                targets=[ast.Attribute(value=ast.Name(id="self"), attr=field)]
            ):
                always.add(field)
            case ast.AnnAssign(
                target=ast.Attribute(value=ast.Name(id="self"), attr=field),
                value=assigned,
            ) if assigned is not None:
                always.add(field)
            case ast.If(
                test=ast.Compare(
                    left=ast.Name(id=param),
                    ops=[ast.IsNot()],
                    comparators=[ast.Constant(value=None)],
                ),
                orelse=[],
            ) if param in optional:
                for item in stmt.body:
                    match item:
                        case ast.Assign(
                            targets=[
                                ast.Attribute(value=ast.Name(id="self"), attr=field)
                            ],
                            value=ast.Name(id=value),
                        ) if value == param:
                            guarded.add(field)
            case ast.Expr(
                value=ast.Call(
                    func=ast.Name(id="setattr"),
                    args=[ast.Name(id="self"), ast.Constant(value=field), _],
                )
            ):
                always.add(field)
    return guarded - always


def _conditional_members(tree: ast.Module) -> set[tuple[str, str]]:
    result = set()
    for cls in _simple_classes(tree).values():
        methods = {f.name: f for f in cls.body if isinstance(f, ast.FunctionDef)}
        if "__init__" not in methods:
            continue
        defined = set(methods)
        for stmt in cls.body:
            if isinstance(stmt, ast.Assign):
                defined.update(t.id for t in stmt.targets if isinstance(t, ast.Name))
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                defined.add(stmt.target.id)
        for member in _optional_assignments(methods["__init__"]) - defined:
            result.add((cls.name, member))
    return result


def _optional_hint(text: str, before: bytes | None, inserted: str) -> str:
    if "is not None" not in text:
        return ""
    edited = set(re.findall(r"\bself\.([a-zA-Z_]\w{0,63})\b", inserted))
    if not edited or (before and len(before) > _MAX_CHARS):
        return ""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        members = _conditional_members(ast.parse(text))
        if members and before:
            members -= _conditional_members(ast.parse(before.decode("utf-8")))
    affected = sorted({f"self.{name}" for _, name in members if name in edited})
    if not affected:
        return ""
    return (
        "\n静态检查提示："
        + "、".join(affected[:3])
        + " 只在参数非空时初始化，默认调用可能缺少属性。"
        "核对省略参数、显式传空值以及旧调用方是否能正常访问。"
    )


def _excess_arguments(tree: ast.Module) -> set[str]:
    """仅判断当前模块内没有重绑定、装饰器或可变参数的独立函数。"""
    defs = {
        n.name: n
        for n in tree.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        and not n.decorator_list
        and n.args.vararg is None
    }
    ambiguous = set()
    calls = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            ambiguous.add(node.id)
        elif isinstance(node, ast.arg):
            ambiguous.add(node.arg)
        elif isinstance(node, ast.alias):
            ambiguous.add(node.asname or node.name.split(".", 1)[0])
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node is not defs.get(node.name):
                ambiguous.add(node.name)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            fn = defs.get(node.func.id)
            if (
                fn
                and len(node.args) > len(fn.args.posonlyargs) + len(fn.args.args)
                and not any(isinstance(arg, ast.Starred) for arg in node.args)
            ):
                calls.add(fn.name)
    return calls - ambiguous


def _returned_keys(tree: ast.Module) -> dict[str, list[set[str]]]:
    """只看模块中具名函数直接返回的字符串键字典，不把内层函数当作外层结果。"""
    shapes = {}
    ambiguous = set()
    for fn in tree.body:
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if fn.name in shapes:
            ambiguous.add(fn.name)
        shapes[fn.name] = []
        for node in ast.walk(fn):
            if node is not fn and isinstance(
                node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
            ):
                ambiguous.add(fn.name)
                break
            if not isinstance(node, ast.Return) or not isinstance(node.value, ast.Dict):
                continue
            keys = node.value.keys
            if not all(
                isinstance(k, ast.Constant) and isinstance(k.value, str) for k in keys
            ):
                ambiguous.add(fn.name)
                break
            shapes[fn.name].append({k.value for k in keys})
    return {
        name: rows for name, rows in shapes.items() if rows and name not in ambiguous
    }


def _contract_hint(text: str, before: bytes | None, inserted: str) -> str:
    shapes = "return" in inserted and "{" in inserted
    if not before or len(before) > _MAX_CHARS or not (shapes or "(" in inserted):
        return ""
    old = before.decode("utf-8")
    if _DYNAMIC.search(text) or _DYNAMIC.search(old):
        return ""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        original_tree, current_tree = ast.parse(old), ast.parse(text)
        excess = _excess_arguments(current_tree)
        if excess and (excess - _excess_arguments(original_tree)) & set(
            re.findall(r"\w+", inserted)
        ):
            return (
                "\n静态检查提示：当前文件中有调用传入的位置参数过多。"
                "请核对函数定义和所有调用处，新增参数时保留原调用方式。"
            )
        if not shapes:
            return ""
        original = _returned_keys(original_tree)
        for name, rows in _returned_keys(current_tree).items():
            previous = original.get(name, [])
            if len(rows) != len(previous) or not previous[0]:
                continue
            if all(keys == previous[0] for keys in previous) and any(
                previous[0] < keys for keys in rows
            ):
                return (
                    "\n静态检查提示：返回对象新增字段。请核对用户是否要求输出这一字段，"
                    "不要把内部状态直接返回。保留原有的缺省行为，按要求验证新旧输入。"
                )
    return ""


def feedback(
    path: Path,
    text: str,
    before: bytes | None,
    inserted: str,
    *,
    verified: bool = False,
) -> str:
    if path.suffix != ".py" or len(text) > _MAX_CHARS:
        return ""
    try:
        try:
            names = _free_names(text)
        except SyntaxError as exc:
            ver = f"{sys.version_info.major}.{sys.version_info.minor}"
            return f"\n静态检查提示：当前 Python {ver} 在第 {exc.lineno or '?'} 行附近发现语法问题。请核对后再运行测试。"
        # 只报告当前编辑刚引入的标识符。不能通过编辑反馈读出文件中未展示的标识符。
        names.intersection_update(re.findall(r"\b\w{1,64}\b", inserted))
        if names and before and len(before) <= _MAX_CHARS:
            names.difference_update(_free_names(before.decode("utf-8")))
        if names:
            return (
                "\n静态检查提示：新增引用可能未定义（"
                + "、".join(sorted(names)[:4])
                + "）。核对参数、导入及调用方，其他函数的局部变量不会自动传入。"
            )
        hint = _optional_hint(text, before, inserted)
        return hint or (_contract_hint(text, before, inserted) if verified else "")
    except (
        SyntaxError,
        ValueError,
        RecursionError,
        OverflowError,
        MemoryError,
        SystemError,
    ):
        # 提示不能改变已成功提交的工具状态。
        return ""


_FRAME = re.compile(
    r'^\s*(?:(?:\{\s*"[\w.-]{1,60}"\s*:\s*"\s*)?File "([^"\r\n]{1,500})", line ([1-9]\d{0,6})(?:,|$)'
    r"|([A-Za-z0-9._:/\\-]{1,500}\.py):([1-9]\d{0,6}):)"
)
_EXPECTED = re.compile(
    r"(?:\bexpected\b|期望|预期)\s*[:：]?\s*(?=[\[{])", re.IGNORECASE
)
_ACTUAL = re.compile(
    r"[\s,，.。;；]*(?:actual\b|received\b|got\b|实际)\s*[:：]?\s*(?=[\[{])",
    re.IGNORECASE,
)


def trace_locations(log: str, paths: list[str]) -> dict[str, int]:
    """堆栈只用于在已知变更中选位置。绝不把日志路径当作可打开的文件。"""
    found = {}
    names = {p.replace("\\", "/"): p for p in paths[:80]}
    tail = log[-16000:]
    if '\\"' in tail:
        tail = re.sub(r"(?<!\\)\\n", "\n", tail).replace('\\"', '"')
    lines = tail.splitlines()
    for line in reversed(lines[-200:]):
        match = _FRAME.match(line)
        if not match:
            continue
        filename = (match[1] or match[3]).replace("\\", "/").replace("//", "/")
        if ".." in filename.split("/"):
            continue
        candidates = [
            original
            for path, original in names.items()
            if filename == path or filename.endswith("/" + path)
        ]
        if len(candidates) == 1:
            found.setdefault(candidates[0], int(match[2] or match[4]))
        if len(found) == 3:
            break
    return found


def _structure_hint(log: str) -> str:
    """只比较明确成对标记的 JSON 值，不执行日志表达式，也不转述键名或值。"""
    decoder = json.JSONDecoder()
    for index, match in enumerate(_EXPECTED.finditer(log)):
        if index >= 10:
            break
        sample = log[match.end() : match.end() + 4096]
        if sample.count("[") + sample.count("{") > 128:
            continue
        try:
            expected, end = decoder.raw_decode(sample)
            if not (mark := _ACTUAL.match(sample, end)):
                continue
            actual, _ = decoder.raw_decode(sample, mark.end())
        except (ValueError, RecursionError, OverflowError):
            continue
        if isinstance(actual, dict) and len(actual) == 1:
            # 常见执行器会为返回值增加一个字段。结构不足以判定时不猜。
            label, value = next(iter(actual.items()))
            if label == "error" and label not in expected:
                continue
            if (
                label in {"value", "result", "data"}
                and label not in expected
                and type(expected) is type(value)
                and (isinstance(value, list) or expected.keys() & value.keys())
            ):
                actual = value
        if isinstance(expected, dict) and isinstance(actual, dict):
            if actual.keys() - expected.keys():
                return "返回对象有额外字段。检查旧接口是否要求完全省略可选字段，空值或空容器也算存在。"
            if expected.keys() - actual.keys():
                return "返回对象缺少字段。对照各分支的完整输出结构。"
            for key in expected.keys() & actual.keys():
                if {type(expected[key]), type(actual[key])} == {dict, list}:
                    return "同一字段的对象与列表类型不一致。对照预期结构，确认需要按键查找还是按顺序列出。"
        if (
            isinstance(expected, list)
            and isinstance(actual, list)
            and len(expected) != len(actual)
        ):
            return "返回的序列长度不符。检查过滤、保序和重复项的处理。"
    return ""


def _unpack_sizes(line: str) -> str:
    """只解释解释器的短元组计数，拒绝长数字、矛盾计数和夹带的文本。"""
    if match := re.fullmatch(
        r"ValueError: not enough values to unpack \(expected ([1-9]|1[0-6]), got ([0-9]|1[0-5])\)",
        line.rstrip(),
    ):
        expected, got = int(match[1]), int(match[2])
        if got < expected:
            return (
                f"解包需要 {expected} 项，只有 {got} 项。先核对生产者与消费方，"
                "检查原来的短记录是否仍然合法。若兼容多种长度，按长度分支后再解包。"
            )
    if match := re.fullmatch(
        r"ValueError: too many values to unpack \(expected ([1-9]|1[0-6])\)",
        line.rstrip(),
    ):
        return (
            f"解包只接收 {int(match[1])} 项。先检查记录的实际长度与调用约定。"
            "如果新增了字段，要同步修改读写两端，并保留旧格式。"
        )
    return ""


_FAILURES = (
    (
        re.compile(
            r"ImportError: .{1,260}from partially initialized module .{1,180}circular import"
        ),
        "导入时对方模块还没初始化，检查两个模块的顶层循环导入。可用参数传递回调、提取公共逻辑或延迟导入，再验证入口。",
    ),
    (
        re.compile(r"TypeError: argument of type 'NoneType' is not iterable"),
        "成员判断的容器是空值。核对可选参数未传时的语义，先区分未提供和空集合，再做成员判断。",
    ),
    (
        re.compile(r"TypeError: 'NoneType' object is not iterable"),
        "迭代对象是空值。核对函数返回值和缺省参数，进入循环或解包前处理未提供的情况。",
    ),
    (
        re.compile(r"TypeError: .{1,32} not supported between instances of "),
        "比较操作两侧类型不一致。对照输入样例，逐个核对字段顺序、索引和实际含义，再进行比较。",
    ),
    (
        re.compile(
            r"TypeError: (?:can only concatenate|unsupported operand type|must be)"
        ),
        "操作数类型不兼容。先核对取值位置与调用约定，避免直接强制转换掩盖错误。",
    ),
    (
        re.compile(r"ValueError: (?:too many|not enough) values to unpack\b"),
        "序列解包数量不符。对照实际字段数，先区分输入类型或版本，再分别解包。核对入口和下游是否仍假设固定长度。",
    ),
    (
        re.compile(
            r"TypeError: .{1,180}(?:unexpected keyword argument|"
            r"required (?:positional|keyword-only) argument|positional arguments? but)"
        ),
        "调用参数和函数签名不一致。核对定义和所有调用方，并保留旧调用方式。",
    ),
    (
        re.compile(r"KeyError:"),
        "读取了缺失的键。检查产生数据的分支和可选字段，不要用默认值掩盖必填项错误。",
    ),
    (
        re.compile(r"IndexError:"),
        "访问越界。核对空输入、最后一个元素以及切片长度。",
    ),
    (
        re.compile(r"(?:NameError|UnboundLocalError):"),
        "名称在当前作用域中不可用。检查定义、导入及各条件分支是否都完成赋值。",
    ),
    (
        re.compile(r"(?:AttributeError|TypeError): .{0,180}NoneType"),
        "遇到空值。检查返回值、未命中及提前退出的分支。",
    ),
    (
        re.compile(
            r"""AttributeError: ['"][^'"]{1,100}['"] object has no attribute """
        ),
        "对象缺少属性。核对默认构造和各分支的初始化、字段命名与读取位置，保留已有调用方式。",
    ),
    (
        re.compile(r"(?:SyntaxError|IndentationError|TabError):"),
        "存在语法或缩进问题。重读报错行及前后文，先恢复可解析状态。",
    ),
)


def failure_hint(log: str) -> str:
    """支持文本与 JSON 中的异常行，仅返回最多两条固定建议，绝不转述日志内容。"""
    found = []
    lines = log[-16000:].replace("\\n", "\n").splitlines()
    for line in reversed(lines[-200:]):
        line = line.lstrip()
        for pattern, message in _FAILURES:
            if pattern.match(line):
                message = _unpack_sizes(line) or message
                if message not in found:
                    found.append(message)
                break
        if len(found) == 2:
            break
    if len(found) < 2 and (summary := _structure_hint(log[-16000:])):
        found.append(summary)
    return " ".join(found)
