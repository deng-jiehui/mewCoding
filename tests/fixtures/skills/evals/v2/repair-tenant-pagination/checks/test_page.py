import json
from pathlib import Path
import unittest

from catalog.service import page


class PageChecks(unittest.TestCase):
    def test_traversal(self):
        rows = json.loads(Path("data/items.json").read_text())
        result, cursor = [], None
        for _ in range(20):
            part = page(rows, "A", 1, cursor)
            result.extend(row["id"] for row in part["items"])
            cursor = part["next_cursor"]
            if cursor is None:
                break
        self.assertEqual(result, ["a1", "a2", "a3", "a4"])
