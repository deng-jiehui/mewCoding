import tempfile
import unittest

from pipeline.runner import run
from pipeline.sink import events


class DeliveryChecks(unittest.TestCase):
    def test_normal(self):
        data = [{"id": "e1"}, {"id": "e2"}]
        with tempfile.TemporaryDirectory() as directory:
            run(data, directory)
            self.assertEqual(events(directory), data)
