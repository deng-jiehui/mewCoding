import json
from pathlib import Path


def read(directory):
    path = Path(directory) / "checkpoint.json"
    return json.loads(path.read_text())["offset"] if path.exists() else 0


def save(directory, offset):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "checkpoint.json"
    pending = path.with_suffix(".pending")
    pending.write_text(json.dumps({"offset": offset}))
    pending.replace(path)
