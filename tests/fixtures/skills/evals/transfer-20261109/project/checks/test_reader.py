from pathlib import Path
import unittest

from streamlog.parser import parse_text
from streamlog.reader import read_records


class ReaderChecks(unittest.TestCase):
    def test_ascii_records(self):
        path = Path("data/ascii.jsonl")
        self.assertEqual(read_records(path, 8), parse_text(
            path.read_text(encoding="utf-8"),
        ))
