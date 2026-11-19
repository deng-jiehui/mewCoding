import json
import sys

from service.api import request


def execute(project, payload):
    options = {"timeout": 30, **payload}
    return request(project, **options)


if __name__ == "__main__":
    data = json.loads(sys.stdin.read())
    print(json.dumps(execute(data["project"], data["payload"])))
