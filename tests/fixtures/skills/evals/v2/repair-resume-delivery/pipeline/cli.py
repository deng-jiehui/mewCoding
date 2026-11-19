import argparse
import json

from pipeline.runner import run
from pipeline.source import read
from pipeline.sink import events


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", default="data/events.json")
    parser.add_argument("--state", default="runtime/job")
    parser.add_argument("--batch-size", type=int, default=2)
    parser.add_argument("--stop", choices=["before_accept", "after_accept"])
    parser.add_argument("--stop-id")
    args = parser.parse_args()
    run(read(args.input), args.state, args.batch_size, args.stop, args.stop_id)
    print(json.dumps(events(args.state)))
