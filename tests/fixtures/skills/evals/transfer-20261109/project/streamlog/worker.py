import argparse

from streamlog.config import DEFAULT_CHUNK_BYTES
from streamlog.output import render
from streamlog.reader import read_records


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("path")
    parser.add_argument("--chunk-bytes", type=int, default=DEFAULT_CHUNK_BYTES)
    args = parser.parse_args()
    print(render(read_records(args.path, args.chunk_bytes)))


if __name__ == "__main__":
    main()
