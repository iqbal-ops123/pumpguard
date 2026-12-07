import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skill" / "pumpguard"))
import holders  # noqa: E402


class KnownWallets(unittest.TestCase):
    def test_sablier_lockup_is_labeled_and_not_an_insider(self):
        lab = holders.known_label("0xE261B366F231B12FCB58D6BBD71E57FAEE82431D")
        self.assertIn("vesting", lab)
        self.assertTrue(holders._not_insider(lab))


if __name__ == "__main__":
    unittest.main()
