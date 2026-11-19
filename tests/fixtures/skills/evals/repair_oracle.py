"""评测侧行为断言；只在独立进程读取候选，不向 Agent 提供隐藏答案。"""

import importlib.util
import json
from pathlib import Path
import sys


def load(workspace, filename):
    spec = importlib.util.spec_from_file_location(
        "candidate", workspace / filename,
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def raises(function, error, **kwargs):
    try:
        function(**kwargs)
    except error:
        return True
    return False


def check(workspace, ident):
    rows = []

    def record(name, kind, function):
        try:
            passed = bool(function())
            detail = None
        except Exception as exc:
            passed, detail = False, f"{type(exc).__name__}: {exc}"
        rows.append({"name": name, "kind": kind, "passed": passed,
                     "error": detail})

    if ident == "repair-alias":
        fn = load(workspace, "request_options.py").build_request
        for value in (0, 10):
            record(f"legacy-{value}", "target", lambda v=value:
                   fn(timeout=v) == {"request_timeout": v})
        record("default", "preserved", lambda:
               fn() == {"request_timeout": 30})
        record("new-parameter", "preserved", lambda:
               fn(request_timeout=8) == {"request_timeout": 8})
        record("unknown", "preserved", lambda:
               raises(fn, TypeError, timout=4))
        record("conflict", "preserved", lambda:
               raises(fn, TypeError, timeout=4, request_timeout=5))
    elif ident == "repair-threshold":
        fn = load(workspace, "shipping.py").shipping
        record("boundary", "target", lambda: fn(100) == 0)
        record("below", "preserved", lambda: fn(99) == 10)
        record("above", "preserved", lambda: fn(101) == 0)
        record("negative", "preserved", lambda:
               raises(fn, ValueError, amount=-1))
    elif ident == "repair-zero-retries":
        fn = load(workspace, "options.py").retry_count
        record("zero", "target", lambda: fn(0) == 0)
        record("none", "preserved", lambda: fn(None) == 3)
        record("positive", "preserved", lambda: fn(2) == 2)
        record("negative", "preserved", lambda:
               raises(fn, ValueError, retries=-1))
    else:
        raise ValueError("没有对应修复判定")
    return rows


if __name__ == "__main__":
    try:
        checks = check(Path(sys.argv[1]), sys.argv[2])
    except Exception as exc:
        checks = [{"name": "load", "kind": "target", "passed": False,
                   "error": f"{type(exc).__name__}: {exc}"}]
    print(json.dumps({"checks": checks}, ensure_ascii=False))
    sys.exit(0 if checks and all(row["passed"] for row in checks) else 1)
