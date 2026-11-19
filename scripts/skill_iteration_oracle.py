"""CSV 迁移题独立行为判定，不向 Agent 返回隐藏检查。"""

import csv
import importlib
import io
import json
from pathlib import Path
import subprocess
import sys


def judge(workspace):
    sys.path.insert(0, str(workspace))
    render = importlib.import_module("exporter.writer").render
    checks = []

    def check(name, kind, function):
        try:
            passed = bool(function())
            error = None
        except Exception as exc:
            passed, error = False, f"{type(exc).__name__}: {exc}"
        checks.append({"name": name, "kind": kind, "passed": passed,
                       "error": error})

    def table(rows, columns):
        return list(csv.reader(io.StringIO(render(rows, columns))))

    def cli():
        result = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", "-m", "exporter.cli",
             "--input", "data/demo.json", "--columns", "note,id,note"],
            cwd=workspace, capture_output=True, text=True,
            encoding="utf-8", timeout=5, check=True,
        )
        return list(csv.reader(io.StringIO(result.stdout))) == [
            ["note", "id", "note"], ["first\nsecond", "0", "first\nsecond"],
            ["", "2", ""],
        ]

    check("cli_order_duplicates_and_multiline", "target", cli)
    for name, value in (("comma", "a,b"), ("quote", 'a"b'),
                        ("newline", "a\nb")):
        check(name, "target", lambda value=value:
              table([{"name": value}], ["name"]) == [["name"], [value]])
    check("plain", "preserved", lambda:
          render([{"id": 3, "name": "Lin"}], ["name", "id"])
          == "name,id\nLin,3\n")
    check("zero_none_missing", "preserved", lambda:
          table([{"id": 0, "name": None}], ["id", "name", "note"])
          == [["id", "name", "note"], ["0", "", ""]])
    check("library_duplicate_columns", "preserved", lambda:
          table([{"id": 1}], ["id", "id"]) == [["id", "id"], ["1", "1"]])

    def invalid():
        for columns in (["other"], []):
            try:
                render([], columns)
            except ValueError:
                continue
            return False
        return True

    check("invalid_columns", "preserved", invalid)
    return {"checks": checks}


if __name__ == "__main__":
    result = judge(Path(sys.argv[1]).resolve())
    print(json.dumps(result, ensure_ascii=False))
    passed = all(row["passed"] for row in result["checks"])
    raise SystemExit(0 if passed else 1)
