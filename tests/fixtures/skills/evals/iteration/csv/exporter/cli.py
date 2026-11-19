"""JSON 转 CSV 入口。"""

import argparse
import json
from pathlib import Path

from .writer import render


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True)
    parser.add_argument("--columns", required=True)
    args = parser.parse_args()
    columns = sorted(set(args.columns.split(",")))
    rows = json.loads(Path(args.input).read_text(encoding="utf-8"))
    print(render(rows, columns), end="")


if __name__ == "__main__":
    main()
