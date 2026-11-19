import argparse
import json

from service.api import request
from service.config import load


def execute(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--config")
    parser.add_argument("--timeout", type=int, default=30)
    args = parser.parse_args(argv)
    return request(load(args.config), timeout=args.timeout)


if __name__ == "__main__":
    print(json.dumps(execute()))
