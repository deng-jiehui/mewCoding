import argparse
from pathlib import Path

from streamlog.output import render
from streamlog.parser import parse_text


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("path")
    args = parser.parse_args()
    print(render(parse_text(Path(args.path).read_text(encoding="utf-8"))))


if __name__ == "__main__":
    main()
