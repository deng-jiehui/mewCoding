import json
from pathlib import Path


def read_records(path, chunk_bytes):
    if chunk_bytes <= 0:
        raise ValueError("chunk_bytes 必须大于 0")
    pending = ""
    records = []
    with Path(path).open("rb") as stream:
        while True:
            chunk = stream.read(chunk_bytes)
            if not chunk:
                break
            pending += chunk.decode("utf-8", errors="replace")
            while "\n" in pending:
                line, pending = pending.split("\n", 1)
                if line.strip():
                    records.append(json.loads(line))
    if pending.strip():
        records.append(json.loads(pending))
    return records
