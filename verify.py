"""Run only this project's in-memory tests."""
import unittest

import test_guard


if __name__ == "__main__":
    unittest.main(module=test_guard, argv=["verify.py"], verbosity=1)
