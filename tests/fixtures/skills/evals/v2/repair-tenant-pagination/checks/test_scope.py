import unittest

from catalog.service import page


class ScopeChecks(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(page([], "missing"),
                         {"items": [], "next_cursor": None})
