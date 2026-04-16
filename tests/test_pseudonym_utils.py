from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pseudonym_utils import canonicalize_username_for_pid, pseudonymize_canonical_username


class PseudonymUtilsTests(unittest.TestCase):
    def test_canonicalization_rules(self):
        # Includes full-width NFKC-normalizable characters.
        value = "  @UsEr\uFF2E\uFF41\uFF4D\uFF45  "
        self.assertEqual(canonicalize_username_for_pid(value), "username")

    def test_deterministic_and_prefixed(self):
        secret = b"test-key"
        canonical = "vitalik"
        pid_1 = pseudonymize_canonical_username(canonical, secret)
        pid_2 = pseudonymize_canonical_username(canonical, secret)
        self.assertEqual(pid_1, pid_2)
        self.assertTrue(pid_1.startswith("usr_"))
        self.assertEqual(len(pid_1), 20)


if __name__ == "__main__":
    unittest.main()
