"""Unit tests for Member 2: Lab Routing and TAT module (scaffold)."""

import unittest

from src.common.constants import LAB_TIERS, MINIMUM_TAT_HOURS


class TestRoutingAndTatScaffold(unittest.TestCase):
    """Placeholder tests verifying routing/TAT constants before Stage 2 implementation."""

    def test_constants_present(self) -> None:
        self.assertEqual(LAB_TIERS, ("L1", "L2", "REFERENCE"))
        self.assertEqual(MINIMUM_TAT_HOURS, 2)


if __name__ == "__main__":
    unittest.main()
