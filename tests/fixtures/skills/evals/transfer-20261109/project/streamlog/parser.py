import json


def parse_text(text):
    return [json.loads(line) for line in text.splitlines() if line.strip()]
