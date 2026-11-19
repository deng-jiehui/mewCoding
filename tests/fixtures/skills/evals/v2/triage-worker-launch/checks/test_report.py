import unittest

from report.service import execute


class ReportChecks(unittest.TestCase):
    def test_render_from_root(self):
        result = execute("check")
        self.assertTrue(result["ok"])
        self.assertEqual(result["content"].strip(), "REPORT R1")
