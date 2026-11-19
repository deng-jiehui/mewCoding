import argparse
import json
from pathlib import Path

from catalog.service import page


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("tenant")
    parser.add_argument("--size", type=int, default=2)
    parser.add_argument("--cursor")
    args = parser.parse_args()
    rows = json.loads(Path("data/items.json").read_text())
    print(json.dumps(page(rows, args.tenant, args.size, args.cursor)))
