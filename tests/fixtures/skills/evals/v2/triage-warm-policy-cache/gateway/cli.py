import argparse
import json

from gateway.service import decide


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("tenant")
    parser.add_argument("version")
    parser.add_argument("amount", type=int)
    args = parser.parse_args()
    print(json.dumps(decide(vars(args))))
