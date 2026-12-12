from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import project_utils
from mass_scrape_github import scrape_github_target
from project_utils import connect_ro, connect_rw, create_timestamped_backup
from sample_pipeline import DEMO_PSEUDONYM_KEY, SAMPLE, OfflineFixtureTransport, build_demo_database
from scrape_one_thread import scrape_magicians_thread


class OfflinePipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.folder = Path(cls.temp.name)
        cls.db = cls.folder / "sample.db"
        cls.summary = build_demo_database(cls.db, cls.folder / "raw")

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_complete_ingestion_and_integrity(self):
        self.assertEqual(self.summary["counts"]["proposals"], 4)
        self.assertEqual(self.summary["counts"]["threads"], 4)
        self.assertEqual(self.summary["counts"]["users"], 10)
        self.assertEqual(self.summary["counts"]["posts"], 30)
        self.assertEqual(self.summary["fixture_http_requests"], 8)
        with closing(connect_ro(self.db)) as conn:
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM discussion_targets WHERE reachability_status != 'done'").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM interactions WHERE source_user_pk=target_user_pk").fetchone()[0], 0)
            types = {row[0] for row in conn.execute("SELECT DISTINCT interaction_type FROM interactions")}
            self.assertEqual(types, {"reply", "mention", "quote"})
            self.assertGreater(conn.execute("SELECT COUNT(*) FROM interactions WHERE platform='github'").fetchone()[0], 0)

    def test_actor_fields_are_pseudonymised(self):
        with closing(connect_ro(self.db)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM users WHERE username_raw IS NOT NULL OR username_norm IS NOT NULL").fetchone()[0], 0)
            pids = [row[0] for row in conn.execute("SELECT username_pid FROM users")]
            self.assertTrue(all(pid.startswith("usr_") and len(pid) == 20 for pid in pids))
            # Platform accounts remain distinct even when the PID label matches.
            self.assertLess(len(set(pids)), len(pids))

    def test_refresh_does_not_duplicate_posts_or_interactions(self):
        db = self.folder / "refresh.db"
        shutil.copy2(self.db, db)
        transport = OfflineFixtureTransport()
        with patch.dict(os.environ, {"PSEUDONYM_KEY": DEMO_PSEUDONYM_KEY}), \
             patch.object(project_utils, "RAW_DATA_DIR", self.folder / "refresh_raw"), \
             patch("requests.sessions.Session.get", autospec=True, side_effect=transport.get):
            conn = connect_rw(db)
            try:
                for target_id, number, source, url in conn.execute("SELECT target_id,proposal_number,source_type,discussion_url FROM discussion_targets").fetchall():
                    kwargs = dict(target_url=url, proposal_number=number, max_retries=1,
                                  timeout_seconds=1, request_delay=0, scrape_run_id=2)
                    if source == "github":
                        scrape_github_target(conn, target_id=target_id, github_token=None, **kwargs)
                    else:
                        scrape_magicians_thread(conn, **kwargs)
                for table in ("users", "threads", "posts", "interactions"):
                    self.assertEqual(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], self.summary["counts"][table])
                self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
            finally:
                conn.close()

    def test_offline_transport_refuses_unexpected_requests(self):
        with self.assertRaisesRegex(RuntimeError, "Offline demo refused"):
            OfflineFixtureTransport().get(None, "https://example.invalid/unexpected")

    def test_empty_globs_leave_database_unchanged(self):
        before = hashlib.sha256(self.db.read_bytes()).digest()
        result = subprocess.run([sys.executable, str(ROOT / "src/build_database.py"), "--db-path", str(self.db),
                                 "--eip-glob", str(self.folder / "missing/*.md"),
                                 "--erc-glob", str(self.folder / "also-missing/*.md")], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("No proposal Markdown files matched", result.stderr)
        self.assertEqual(hashlib.sha256(self.db.read_bytes()).digest(), before)

    def test_append_updates_metadata_without_deleting_linked_threads(self):
        db = self.folder / "append.db"
        shutil.copy2(self.db, db)
        env = os.environ.copy()
        env["PSEUDONYM_KEY"] = DEMO_PSEUDONYM_KEY
        subprocess.run([sys.executable, str(ROOT / "src/build_database.py"), "--db-path", str(db),
                        "--eip-glob", str(SAMPLE / "EIPS/*.md"), "--erc-glob", str(SAMPLE / "ERCS/*.md"),
                        "--append", "--skip-backup"], env=env, check=True, capture_output=True)
        with closing(connect_ro(db)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM threads").fetchone()[0], 4)
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_read_only_connection_handles_uri_characters(self):
        db = self.folder / "data #1 + example.db"
        shutil.copy2(self.db, db)
        conn = connect_ro(db)
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0], 30)
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute("DELETE FROM posts")
        finally:
            conn.close()

    def test_backup_includes_committed_wal_pages(self):
        db = self.folder / "wal.db"
        writer = sqlite3.connect(db)
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE example(value INTEGER)")
        writer.execute("INSERT INTO example VALUES (42)")
        writer.commit()
        try:
            with patch.object(project_utils, "BACKUP_DIR", self.folder / "backups"):
                backup = create_timestamped_backup(db, "test")
            conn = sqlite3.connect(backup)
            try:
                self.assertEqual(conn.execute("SELECT value FROM example").fetchone()[0], 42)
            finally:
                conn.close()
        finally:
            writer.close()


if __name__ == "__main__":
    unittest.main()
