from __future__ import annotations

import sqlite3
import sys
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from build_identity_links import fetch_author_pids, fetch_user_pids, upsert_identity_link
from identity_resolution_utils import make_author_pid_key, make_user_pid_key, normalize_pid
from schema import apply_schema_v1


class ExactPidLinkTests(unittest.TestCase):
    def test_pid_validation_and_normalization(self):
        self.assertEqual(normalize_pid("usr_abcdefghijklmnop"), "usr_ABCDEFGHIJKLMNOP")
        for value in (None, "Alice", "usr_short", "usr_0000000000000000"):
            self.assertEqual(normalize_pid(value), "")

    def test_only_valid_matching_pids_are_eligible(self):
        with closing(sqlite3.connect(":memory:")) as conn:
            apply_schema_v1(conn)
            conn.execute("INSERT INTO proposals(proposal_number) VALUES (1)")
            conn.executemany("INSERT INTO users(platform,user_platform_id,username_pid) VALUES ('github',?,?)",
                             [("1", "usr_ABCDEFGHIJKLMNOP"), ("2", "usr_BBCDEFGHIJKLMNOP"), ("3", None)])
            conn.executemany("INSERT INTO proposal_authors(proposal_number,author_name_raw,author_name_norm) VALUES (1,?,?)",
                             [("usr_abcdefghijklmnop", "usr_abcdefghijklmnop"), ("plain name", "plain name")])
            self.assertEqual(fetch_user_pids(conn) & fetch_author_pids(conn), {"usr_ABCDEFGHIJKLMNOP"})

    def test_link_upsert_is_idempotent(self):
        with closing(sqlite3.connect(":memory:")) as conn:
            apply_schema_v1(conn)
            conn.execute("INSERT INTO identities(canonical_name) VALUES ('usr_ABCDEFGHIJKLMNOP')")
            pid = "usr_ABCDEFGHIJKLMNOP"
            for _ in range(2):
                for key in (make_author_pid_key(pid), make_user_pid_key(pid)):
                    upsert_identity_link(conn, identity_id=1, key=key, confidence_score=1.0,
                                         method="pid_exact", review_state="approved", evidence={"pid": pid})
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM identity_links").fetchone()[0], 2)


if __name__ == "__main__":
    unittest.main()
