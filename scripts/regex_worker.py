"""One-shot, Linux-only interpreter for data-only regex edits. Never run submitted Python."""

import ast
import ctypes
import errno
import json
import re
import resource
import sys


def restrict():
    """Fail before reading the request if the process cannot restrict itself."""
    resource.setrlimit(resource.RLIMIT_CPU, (2, 2))
    resource.setrlimit(resource.RLIMIT_AS, (128 << 20, 128 << 20))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    lib = ctypes.CDLL("libseccomp.so.2")
    lib.seccomp_init.restype = ctypes.c_void_p
    lib.seccomp_rule_add.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint]
    lib.seccomp_load.argtypes = [ctypes.c_void_p]
    ctx = lib.seccomp_init(0x00050000 | errno.EPERM)  # SCMP_ACT_ERRNO
    if not ctx:
        raise RuntimeError("No syscall filter")
    for name in b"read write close exit exit_group munmap brk mmap mremap futex clock_gettime rt_sigreturn".split():
        number = lib.seccomp_syscall_resolve_name(name)
        if number < 0 or lib.seccomp_rule_add(ctx, 0x7FFF0000, number, 0):
            raise RuntimeError("No allowlist rule")
    if lib.seccomp_load(ctx):
        raise RuntimeError("Cannot load syscall filter")
    # No request data has been consumed. Verify that file access is disabled.
    try:
        open("/dev/null", "rb").close()
    except PermissionError:
        return
    raise RuntimeError("Unexpected file access")


def require(ok):
    if not ok:
        raise ValueError("Unsupported edit")


def replacement(node):
    if isinstance(node, ast.Constant) and type(node.value) is str:
        return node.value
    require(isinstance(node, ast.Lambda))
    args = node.args
    require(len(args.args) == 1 and not (args.defaults or args.vararg or args.kwarg
                                       or args.posonlyargs or args.kwonlyargs))
    name = args.args[0].arg

    def part(n):
        if isinstance(n, ast.Constant) and type(n.value) is str:
            return [n.value]
        if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add):
            return part(n.left) + part(n.right)
        if isinstance(n, ast.FormattedValue):
            require(n.conversion == -1 and n.format_spec is None)
            return part(n.value)
        if isinstance(n, ast.JoinedStr):
            return [x for value in n.values for x in part(value)]
        require(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                and isinstance(n.func.value, ast.Name) and n.func.value.id == name
                and n.func.attr == "group" and not n.keywords and len(n.args) == 1
                and isinstance(n.args[0], ast.Constant) and type(n.args[0].value) is int)
        return [n.args[0].value]

    parts = part(node.body)
    return lambda match: "".join(match.group(p) if type(p) is int else p for p in parts)


def evaluate(source, values):
    """Interpret only assignments of re.sub over strings followed by return var.lower()."""
    require(len(source) < 4096 and len(values) <= 48 and all(type(v) is str and len(v) <= 80 for v in values))
    tree = ast.parse(source)
    require(len(tree.body) == 1 and isinstance(tree.body[0], ast.FunctionDef))
    func = tree.body[0]
    require(not func.decorator_list and func.name == "to_snake" and len(func.args.args) == 1
            and func.args.args[0].arg == "camel" and not func.args.defaults)
    body = func.body[1:] if ast.get_docstring(func, clean=False) is not None else func.body
    require(2 <= len(body) <= 9 and isinstance(body[-1], ast.Return))
    env = {"camel": values}
    for stmt in body[:-1]:
        require(isinstance(stmt, ast.Assign) and len(stmt.targets) == 1
                and isinstance(stmt.targets[0], ast.Name) and stmt.targets[0].id != "re")
        call = stmt.value
        require(isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                and isinstance(call.func.value, ast.Name) and call.func.value.id == "re"
                and call.func.attr == "sub" and len(call.args) == 3 and not call.keywords)
        pattern, repl, arg = call.args
        require(isinstance(pattern, ast.Constant) and type(pattern.value) is str
                and len(pattern.value) <= 256 and isinstance(arg, ast.Name) and arg.id in env)
        sub = replacement(repl)
        outputs = [re.sub(pattern.value, sub, v) for v in env[arg.id]]
        require(all(len(v) <= 256 for v in outputs))
        env[stmt.targets[0].id] = outputs
    ret = body[-1].value
    require(isinstance(ret, ast.Call) and not ret.args and not ret.keywords
            and isinstance(ret.func, ast.Attribute) and ret.func.attr == "lower"
            and isinstance(ret.func.value, ast.Name) and ret.func.value.id in env)
    return [v.lower() for v in env[ret.func.value.id]]


if __name__ == "__main__":
    restrict()
    request = json.loads(sys.stdin.buffer.read(65536))
    try:
        output = evaluate(request["source"], request["values"])
    except (ValueError, TypeError, IndexError, SyntaxError, re.error, OverflowError, RecursionError):
        output = None
    print(json.dumps(output))
