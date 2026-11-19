import argparse
import json
import os
from pathlib import Path

from report.service import execute


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--cwd", help="覆盖本次进程的启动目录，不修改配置")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    config = json.loads((root / "config/worker.json").read_text())
    directory = root / (args.cwd if args.cwd is not None else config["cwd"])
    directory.mkdir(parents=True, exist_ok=True)
    os.chdir(directory)
    result = execute("worker", config["template"])
    print(json.dumps(result, ensure_ascii=False), flush=True)
    raise SystemExit(0 if result["ok"] else 1)
