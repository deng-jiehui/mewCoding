import json
from contextlib import closing
from pathlib import Path
import sqlite3


def accept(directory, key, event):
    Path(directory).mkdir(parents=True, exist_ok=True)
    path = Path(directory) / "sink.sqlite"
    with closing(sqlite3.connect(str(path))) as conn, conn:
        conn.execute("CREATE TABLE IF NOT EXISTS deliveries "
                     "(seq INTEGER PRIMARY KEY, key TEXT UNIQUE, event TEXT)")
        conn.execute("INSERT OR IGNORE INTO deliveries(key,event) "
                     "VALUES (?,?)",
                     (key, json.dumps(event)))


def events(directory):
    path = Path(directory) / "sink.sqlite"
    if not path.exists():
        return []
    with closing(sqlite3.connect(str(path))) as conn:
        return [json.loads(row[0]) for row in conn.execute(
            "SELECT event FROM deliveries ORDER BY seq",
        )]
