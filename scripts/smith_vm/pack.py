"""Build an uncompressed newc archive without host extraction or device files."""
import itertools
import stat
from pathlib import Path


class Archive:
    def __init__(self, stream):
        self.file = stream
        self.seq = itertools.count(1)
        self.seen = set()

    def add(self, key, data=b"", mode=stat.S_IFREG | 0o444):
        if key.startswith("/") or any(s in ("", ".", "..") for s in key.split("/")) or "\0" in key:
            raise ValueError(key)
        if key in self.seen:
            raise ValueError("Duplicate "+key)
        parent = key.rpartition("/")[0]
        if parent and parent not in self.seen:
            self.add(parent, mode=stat.S_IFDIR | 0o755)
        self.seen.add(key)
        name = key.encode()+b"\0"
        fields = (next(self.seq), mode, 0, 0, 1, 1, len(data), 0, 0, 0, 0, len(name), 0)
        header = b"070701"+b"".join(b"%08x" % v for v in fields)+name
        for chunk in (header, data):
            self.file.write(chunk)
            self.file.write(b"\0" * (-len(chunk) % 4))

    def finish(self):
        self.add("TRAILER!!!", mode=0)
        self.file.write(b"\0" * (-self.file.tell() % 512))
