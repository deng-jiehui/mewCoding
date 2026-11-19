"""前后共用的行为断言；仅用标准库，修改候选代码时保持本文件不变。"""

import unittest

from request_options import build_request


class AliasChecks(unittest.TestCase):
    """目标行为：旧参数应与新参数等效，包括零值。"""

    def test_old_alias(self):
        self.assertEqual(build_request(timeout=10), {"request_timeout": 10})

    def test_zero_alias(self):
        self.assertEqual(build_request(timeout=0), {"request_timeout": 0})


class PreservedChecks(unittest.TestCase):
    """保留行为：新参数、默认值、未知参数及冲突处理。"""

    def test_new_parameter(self):
        self.assertEqual(
            build_request(request_timeout=15), {"request_timeout": 15},
        )

    def test_default(self):
        self.assertEqual(build_request(), {"request_timeout": 30})

    def test_unknown_parameter(self):
        with self.assertRaises(TypeError):
            build_request(timout=10)

    def test_conflicting_parameters(self):
        with self.assertRaises(TypeError):
            build_request(timeout=10, request_timeout=15)


if __name__ == "__main__":
    unittest.main(verbosity=2)
