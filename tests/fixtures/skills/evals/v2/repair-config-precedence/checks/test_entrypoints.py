import unittest

from service.api import request
from service.cli import execute
from service.worker import execute as worker


class EntryChecks(unittest.TestCase):
    def test_cli_project_value(self):
        result = execute(["--config", "config/request.json"])
        self.assertEqual(result["timeout"], 8)

    def test_worker_project_value(self):
        self.assertEqual(worker({"timeout": 8}, {})["timeout"], 8)

    def test_api(self):
        self.assertEqual(request({"timeout": 8})["timeout"], 8)
