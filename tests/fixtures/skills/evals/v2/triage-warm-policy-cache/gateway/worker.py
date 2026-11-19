import json
import sys

from gateway.service import decide


if __name__ == "__main__":
    for seq, line in enumerate(sys.stdin, 1):
        result = decide(json.loads(line))
        result["sequence"] = seq
        print(json.dumps(result), flush=True)
