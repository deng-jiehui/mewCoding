import json

from report.service import execute


if __name__ == "__main__":
    result = execute("cli")
    print(json.dumps(result, ensure_ascii=False), flush=True)
    raise SystemExit(0 if result["ok"] else 1)
