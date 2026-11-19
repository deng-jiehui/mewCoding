import unittest

from gateway.service import decide


class PolicyChecks(unittest.TestCase):
    def test_single_identity(self):
        request = {"tenant": "A", "version": "v1", "amount": 5}
        self.assertTrue(decide(request)["allowed"])
