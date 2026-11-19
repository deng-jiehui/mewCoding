"""同进程批量入口。"""

import argparse
import json
import sys

from . import service, sticky


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sticky", action="store_true")
    args = parser.parse_args()
    handle = sticky.handle if args.sticky else service.handle
    for request in json.load(sys.stdin):
        print(json.dumps(handle(request)))


if __name__ == "__main__":
    main()
