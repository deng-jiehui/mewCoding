"""Restricted interpreter for small train functions. Never compile or call submitted code."""

import ast
import itertools
import json
import operator
import sys

if __name__ == "__main__":
    # Isolated Python (-I -S) excludes the script directory. Import only the trusted sibling.
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from regex_worker import require, restrict
else:
    from scripts.regex_worker import require


def expression(node, env):
    def value(n):
        return expression(n, env)

    if isinstance(node, ast.Name):
        return env[node.id]
    if isinstance(node, ast.Constant):
        require(type(node.value) in (str, int, bool, type(None)))
        return node.value
    if isinstance(node, ast.Tuple):
        return tuple(value(e) for e in node.elts)
    if isinstance(node, ast.Subscript):
        text = value(node.value)
        require(type(text) is str)
        if isinstance(node.slice, ast.Slice):
            s = node.slice
            return text[slice(*(value(x) if x else None for x in (s.lower, s.upper, s.step)))]
        return text[value(node.slice)]
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return not value(node.operand)
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub)):
        a, b = value(node.left), value(node.right)
        require(type(a) is int and type(b) is int)
        return a+b if isinstance(node.op, ast.Add) else a-b
    if isinstance(node, ast.Compare) and len(node.ops) == 1:
        a, b = value(node.left), value(node.comparators[0])
        require(type(a) is str and type(b) in (str, tuple))
        if isinstance(node.ops[0], (ast.In, ast.NotIn)):
            return (a in b) == isinstance(node.ops[0], ast.In)
        if isinstance(node.ops[0], (ast.Eq, ast.NotEq)):
            return (a == b) == isinstance(node.ops[0], ast.Eq)
    if isinstance(node, ast.Call) and not node.keywords:
        args = [value(a) for a in node.args]
        if isinstance(node.func, ast.Attribute):
            text = value(node.func.value)
            require(type(text) is str)
            methods = {"lstrip": str.lstrip, "strip": str.strip, "rstrip": str.rstrip,
                       "startswith": str.startswith}
            return methods[node.func.attr](text, *args)
        if isinstance(node.func, ast.Name):
            if node.func.id == "tee" and len(args) == 1:
                return itertools.tee(args[0])
            if node.func.id == "islice" and 2 <= len(args) <= 4:
                return itertools.islice(*args)
            if node.func.id == "bool" and len(args) == 1:
                return bool(args[0])
    raise ValueError("Unsupported expression")


def compare_fields(body, sample):
    stmt, = body
    require(isinstance(stmt, ast.Return) and isinstance(stmt.value, ast.Compare))
    expr = stmt.value
    op, = expr.ops
    right, = expr.comparators
    limit, current = sample
    require(type(limit) is type(current) is int and min(limit, current) > 0)
    fields = {("self", "max_attempt_number"): limit, ("retry_state", "attempt_number"): current}

    def read(node):
        require(isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name))
        return fields[node.value.id, node.attr]

    operations = {ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt,
                  ast.GtE: operator.ge, ast.Eq: operator.eq, ast.NotEq: operator.ne}
    return operations[type(op)](read(expr.left), read(right))


def rectangle(body, sample):
    """Interpret a fixed unpack, float conversions and a literal ValueError fallback."""
    block, = body
    require(isinstance(block, ast.Try) and not block.orelse and not block.finalbody)
    handler, = block.handlers
    require(isinstance(handler.type, ast.Name) and handler.type.id == "ValueError" and not handler.name)
    assign, result = block.body
    require(isinstance(assign, ast.Assign) and isinstance(assign.value, ast.Name) and assign.value.id == "o")
    target, = assign.targets
    require(isinstance(target, ast.Tuple) and len(target.elts) == 4)
    names = [n.id for n in target.elts if isinstance(n, ast.Name)]
    require(len(set(names)) == 4 and not set(names).intersection(("float", "ValueError")))
    fallback, = handler.body
    for stmt in (fallback, result):
        require(isinstance(stmt, ast.Return) and isinstance(stmt.value, ast.Tuple) and len(stmt.value.elts) == 4)
    require(all(isinstance(n, ast.Constant) and type(n.value) is float for n in fallback.value.elts))
    order = []
    for call in result.value.elts:
        require(isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                and call.func.id == "float" and not call.keywords)
        arg, = call.args
        require(isinstance(arg, ast.Name) and arg.id in names)
        order.append(arg.id)
    try:
        values = dict(zip(names, sample, strict=True))
        return [float(values[k]) for k in order]
    except ValueError:
        return [n.value for n in fallback.value.elts]


def evaluate(name, source, sample, *, guards=False):
    require(len(source) <= 4096 and name in ("split_at", "iscommentline", "__call__", "parse_rect"))
    fn, = ast.parse(source).body
    require(isinstance(fn, ast.FunctionDef) and fn.name == name and not fn.decorator_list)
    if name in ("__call__", "parse_rect"):
        args = fn.args
        require(not (args.vararg or args.kwarg or args.defaults or args.kwonlyargs or args.posonlyargs))
        if name == "__call__":
            require([a.arg for a in args.args] == ["self", "retry_state"])
            return compare_fields(fn.body, sample)
        require([a.arg for a in args.args] == ["o"])
        return rectangle(fn.body, sample)
    seq = name == "split_at"
    require([a.arg for a in fn.args.args] == (["n", "seq"] if seq else ["line"]))
    if seq:
        n, items = sample
        require(type(n) is int and 0 <= n <= 32 and type(items) is list and len(items) <= 32)
        env = dict(n=n, seq=iter(items))
    else:
        require(type(sample) is str and len(sample) <= 80)
        env = dict(line=sample, COMMENTCHARS="#;")
    body = fn.body[1:] if ast.get_docstring(fn, clean=False) is not None else fn.body
    require(1 <= len(body) <= 8 and isinstance(body[-1], ast.Return))
    for stmt in body[:-1]:
        if guards and not seq and isinstance(stmt, ast.If):
            # Only a string emptiness guard with a literal boolean early return.
            require(not stmt.orelse and len(stmt.body) == 1 and isinstance(stmt.body[0], ast.Return)
                    and isinstance(stmt.body[0].value, ast.Constant)
                    and type(stmt.body[0].value.value) is bool
                    and isinstance(stmt.test, ast.UnaryOp) and isinstance(stmt.test.op, ast.Not)
                    and isinstance(stmt.test.operand, ast.Name))
            text = env[stmt.test.operand.id]
            require(type(text) is str)
            if not text:
                return stmt.body[0].value.value
            continue
        require(isinstance(stmt, ast.Assign) and len(stmt.targets) == 1)
        target = stmt.targets[0]
        result = expression(stmt.value, env)
        unpack = isinstance(target, ast.Tuple)
        for var, v in zip(target.elts if unpack else [target], result if unpack else [result], strict=True):
            require(isinstance(var, ast.Name) and var.id not in ("tee", "islice", "bool", "COMMENTCHARS"))
            env[var.id] = v
    result = expression(body[-1].value, env)
    if not seq:
        require(type(result) is bool)
        return result
    require(type(result) is tuple and len(result) == 2)
    require(all(iter(it) is it for it in result))
    return [list(it) for it in result]


if __name__ == "__main__":
    restrict()
    data = json.loads(sys.stdin.buffer.read(65536))
    try:
        outputs = [evaluate(data["name"], data["source"], x, guards=data.get("guards", False))
                   for x in data["samples"]]
    except (ValueError, TypeError, IndexError, KeyError, SyntaxError, OverflowError, RecursionError):
        outputs = None
    print(json.dumps(outputs))
