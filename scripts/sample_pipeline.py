"""Run the real collectors against a small, explicitly synthetic HTTP fixture."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "data" / "sample"
sys.path.insert(0, str(ROOT / "src"))

import project_utils
from mass_scrape_github import scrape_github_target
from project_utils import connect_rw, finish_scrape_run, start_scrape_run
from scrape_one_thread import scrape_magicians_thread

# Public fixed value for invented sample accounts only. Never use on research data.
DEMO_PSEUDONYM_KEY = "synthetic-example-only-not-a-research-secret"


class FixtureResponse:
    status_code = 200
    headers: dict[str, str] = {}

    def __init__(self, payload):
        self.payload = payload

    def json(self):
        return copy.deepcopy(self.payload)


class OfflineFixtureTransport:
    """Fail on every URL not explicitly present in the checked-in fixture."""

    def __init__(self, fixture_path: Path = SAMPLE / "api_responses.json"):
        self.responses = json.loads(fixture_path.read_text(encoding="utf-8"))
        self.requested_urls: list[str] = []

    def get(self, _session, url: str, **_kwargs):
        if url not in self.responses:
            raise RuntimeError(f"Offline demo refused an unrecognised URL: {url}")
        self.requested_urls.append(url)
        return FixtureResponse(self.responses[url])


def build_demo_database(db_path: Path, raw_dir: Path) -> dict:
    """Build a fresh database without contacting any external service."""
    db_path = db_path.resolve()
    if db_path.exists():
        raise FileExistsError(f"Demo database already exists: {db_path}. Choose a new output directory.")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["PSEUDONYM_KEY"] = DEMO_PSEUDONYM_KEY
    subprocess.run(
        [sys.executable, str(ROOT / "src" / "build_database.py"),
         "--db-path", str(db_path), "--eip-glob", str(SAMPLE / "EIPS" / "*.md"),
         "--erc-glob", str(SAMPLE / "ERCS" / "*.md"), "--skip-backup"],
        cwd=ROOT, env=env, check=True,
    )
    transport = OfflineFixtureTransport()
    with patch.dict(os.environ, {"PSEUDONYM_KEY": DEMO_PSEUDONYM_KEY}), \
         patch.object(project_utils, "RAW_DATA_DIR", raw_dir), \
         patch("requests.sessions.Session.get", autospec=True, side_effect=transport.get):
        conn = connect_rw(db_path)
        try:
            run_id = start_scrape_run(conn, job_name="synthetic_offline_demo", config_json='{"synthetic":true}')
            targets = conn.execute(
                "SELECT target_id, proposal_number, source_type, discussion_url FROM discussion_targets ORDER BY proposal_number"
            ).fetchall()
            for target_id, number, source, url in targets:
                options = dict(target_url=url, proposal_number=number, max_retries=1,
                               timeout_seconds=1, request_delay=0, scrape_run_id=run_id)
                if source == "magicians":
                    scrape_magicians_thread(conn, **options)
                elif source == "github":
                    scrape_github_target(conn, target_id=target_id, github_token=None, **options)
                else:
                    raise RuntimeError(f"Unexpected source in synthetic fixture: {source}")
            counts = {name: conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
                      for name in ("proposals", "threads", "users", "posts", "interactions")}
            violations = conn.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise RuntimeError(f"Demo database has {len(violations)} foreign-key violations")
            finish_scrape_run(conn, scrape_run_id=run_id, status="success",
                              records_inserted=counts["posts"] + counts["interactions"])
        finally:
            conn.close()
    return {"synthetic": True, "counts": counts,
            "fixture_sha256": hashlib.sha256((SAMPLE / "api_responses.json").read_bytes()).hexdigest(),
            "fixture_http_requests": len(transport.requested_urls),
            "external_http_requests": 0}
