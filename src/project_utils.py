from __future__ import annotations

import html
import json
import os
import re
import sqlite3
import subprocess
from contextlib import closing
from hashlib import sha256
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from pseudonym_utils import (
    canonicalize_username_for_pid,
    get_pseudonym_key_from_env,
    pseudonymize_canonical_username,
    select_username_source,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB_PATH = PROJECT_ROOT / "eip_network.db"
BACKUP_DIR = PROJECT_ROOT / "backups"
RAW_DATA_DIR = PROJECT_ROOT / "raw_data"

QUOTE_BLOCK_RE = re.compile(r"<blockquote\b[^>]*>.*?</blockquote>", re.IGNORECASE | re.DOTALL)
CODE_BLOCK_RE = re.compile(r"<pre\b[^>]*>.*?</pre>", re.IGNORECASE | re.DOTALL)
INLINE_CODE_RE = re.compile(r"<code\b[^>]*>.*?</code>", re.IGNORECASE | re.DOTALL)
TAG_RE = re.compile(r"<[^>]+>")
WHITESPACE_RE = re.compile(r"\s+")
QUOTE_POST_RE = re.compile(r'data-post="(\d+)"', re.IGNORECASE)
MENTION_ANCHOR_RE = re.compile(
    r'class="mention"[^>]*>\s*@([A-Za-z0-9_.-]+)\s*</a>', re.IGNORECASE
)
MENTION_TEXT_RE = re.compile(r"(?<!\w)@([A-Za-z0-9_.-]{2,})")
AUTHOR_EMAIL_RE = re.compile(r"<[^>]+>")
AUTHOR_HANDLE_RE = re.compile(r"\([^\)]+\)")

ACCEPTED_STATUSES = {"final", "living"}
REJECTED_STATUSES = {"withdrawn", "stagnant"}


def resolve_db_path(db_path: Optional[str] = None) -> Path:
    raw_path = db_path or os.getenv("EIP_DB_PATH")
    if raw_path:
        candidate = Path(raw_path)
    else:
        candidate = DEFAULT_DB_PATH

    if not candidate.is_absolute():
        candidate = (PROJECT_ROOT / candidate).resolve()
    return candidate


def create_timestamped_backup(db_path: Path, actor: str) -> Optional[Path]:
    if not db_path.exists():
        return None

    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    safe_actor = re.sub(r"[^A-Za-z0-9_.-]", "_", actor.strip() or "script")
    backup_path = BACKUP_DIR / f"{db_path.stem}_{safe_actor}_{timestamp}.db"
    # SQLite's backup API also captures committed pages still in a WAL file.
    with closing(connect_ro(db_path)) as source, closing(sqlite3.connect(backup_path)) as target:
        source.backup(target)
    return backup_path


def connect_rw(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(db_path)
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def connect_ro(db_path: Path) -> sqlite3.Connection:
    if not db_path.exists():
        raise FileNotFoundError(f"Database not found: {db_path}")
    uri = db_path.resolve().as_uri() + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def detect_script_version() -> str:
    try:
        completed = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        value = completed.stdout.strip()
        return value or "unknown"
    except Exception:
        return "unknown"


def classify_discussion_source(url: Optional[str]) -> str:
    if not url:
        return "other"

    value = url.lower()
    if "ethereum-magicians.org" in value:
        return "magicians"
    if "github.com" in value:
        return "github"
    return "other"


def map_status_to_binary(status: Optional[str]) -> Optional[str]:
    if not status:
        return None

    value = status.strip().lower()
    if value in ACCEPTED_STATUSES:
        return "accepted"
    if value in REJECTED_STATUSES:
        return "rejected"
    return None


def normalize_username(username: Optional[str]) -> Optional[str]:
    if username is None:
        return None
    value = username.strip().lower()
    return value or None


def actor_label_from_pid(
    *,
    username_pid: Optional[str],
    user_pk: Optional[int],
) -> str:
    if username_pid is not None and str(username_pid).strip() != "":
        return str(username_pid).strip()
    if user_pk is not None:
        return f"uid_{int(user_pk)}"
    return "uid_unknown"


def normalize_author_name(author: Optional[str]) -> str:
    if not author:
        return ""

    cleaned = AUTHOR_EMAIL_RE.sub("", author)
    cleaned = AUTHOR_HANDLE_RE.sub("", cleaned)
    cleaned = " ".join(cleaned.split()).strip()
    return cleaned


def clean_cooked_html(cooked_html: Optional[str]) -> str:
    if not cooked_html:
        return ""

    text = cooked_html
    text = QUOTE_BLOCK_RE.sub(" ", text)
    text = CODE_BLOCK_RE.sub(" ", text)
    text = INLINE_CODE_RE.sub(" ", text)
    text = TAG_RE.sub(" ", text)
    text = html.unescape(text)
    text = WHITESPACE_RE.sub(" ", text).strip()
    return text


def extract_quote_post_numbers(post: dict[str, Any]) -> set[int]:
    cooked = post.get("cooked") or ""
    values = set()
    for match in QUOTE_POST_RE.findall(cooked):
        try:
            values.add(int(match))
        except ValueError:
            continue
    return values


def extract_mentions(post: dict) -> set[str]:
    mentions: set[str] = set()

    structured_mentions = post.get("mentioned_users", [])
    if isinstance(structured_mentions, list):
        for item in structured_mentions:
            if isinstance(item, dict):
                username = normalize_username(item.get("username"))
            else:
                username = normalize_username(str(item))
            if username:
                mentions.add(username)

    cooked = post.get("cooked") or ""
    for match in MENTION_ANCHOR_RE.findall(cooked):
        username = normalize_username(match)
        if username:
            mentions.add(username)

    for match in MENTION_TEXT_RE.findall(cooked):
        username = normalize_username(match)
        if username:
            mentions.add(username)

    return mentions


def ensure_raw_payload(
    payload: Any,
    source_type: str,
    fetched_at: str,
    source_url: str,
) -> tuple[str, str]:
    RAW_DATA_DIR.mkdir(parents=True, exist_ok=True)
    source_folder = RAW_DATA_DIR / source_type / fetched_at[:10]
    source_folder.mkdir(parents=True, exist_ok=True)

    if isinstance(payload, str):
        data = payload.encode("utf-8")
    else:
        data = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")

    digest = sha256(data).hexdigest()
    safe_name = re.sub(r"[^A-Za-z0-9_.-]", "_", source_url)[:80] or "payload"
    filename = f"{fetched_at.replace(':', '').replace('-', '').replace('Z', '')}_{safe_name}_{digest[:12]}.json"
    payload_path = source_folder / filename
    payload_path.write_bytes(data)
    return str(payload_path), digest


def start_scrape_run(
    db_connection: sqlite3.Connection,
    *,
    job_name: str,
    config_json: str,
) -> int:
    cursor = db_connection.cursor()
    cursor.execute(
        """
        INSERT INTO scrape_runs (
            job_name,
            started_at,
            git_commit_or_version,
            config_json,
            status,
            records_inserted,
            records_failed
        )
        VALUES (?, ?, ?, ?, 'running', 0, 0)
        """,
        (job_name, utc_now_iso(), detect_script_version(), config_json),
    )
    db_connection.commit()
    return int(cursor.lastrowid)


def finish_scrape_run(
    db_connection: sqlite3.Connection,
    *,
    scrape_run_id: int,
    status: str,
    records_inserted: int = 0,
    records_failed: int = 0,
) -> None:
    cursor = db_connection.cursor()
    cursor.execute(
        """
        UPDATE scrape_runs
        SET ended_at = ?,
            status = ?,
            records_inserted = ?,
            records_failed = ?
        WHERE scrape_run_id = ?
        """,
        (utc_now_iso(), status, records_inserted, records_failed, scrape_run_id),
    )
    db_connection.commit()


def record_raw_payload(
    db_connection: sqlite3.Connection,
    *,
    source_type: str,
    source_url: str,
    http_status: int,
    payload: Any,
    scrape_run_id: Optional[int],
) -> int:
    fetched_at = utc_now_iso()
    payload_path, payload_hash = ensure_raw_payload(payload, source_type, fetched_at, source_url)
    cursor = db_connection.cursor()
    cursor.execute(
        """
        INSERT INTO raw_payloads (
            source_type,
            source_url,
            fetched_at,
            http_status,
            payload_hash,
            payload_path,
            scrape_run_id
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            source_type,
            source_url,
            fetched_at,
            http_status,
            payload_hash,
            payload_path,
            scrape_run_id,
        ),
    )
    db_connection.commit()
    return int(cursor.lastrowid)


def ensure_user(
    db_connection: sqlite3.Connection,
    *,
    platform: str,
    user_platform_id: str,
    username_raw: Optional[str],
    external_profile_url: Optional[str] = None,
    join_date: Optional[str] = None,
    persist_usernames: bool = False,
) -> int:
    username_norm = normalize_username(username_raw)
    source_value, _source_field = select_username_source(username_norm, username_raw)
    if source_value is None:
        source_value = f"{platform}:{user_platform_id}"
    username_pid = None
    if source_value is not None:
        secret_key = get_pseudonym_key_from_env("PSEUDONYM_KEY")
        canonical = canonicalize_username_for_pid(source_value)
        if canonical:
            username_pid = pseudonymize_canonical_username(canonical, secret_key)
    cursor = db_connection.cursor()
    cursor.execute(
        """
        INSERT INTO users (
            platform,
            user_platform_id,
            username_raw,
            username_norm,
            username_pid,
            external_profile_url,
            join_date
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(platform, user_platform_id)
        DO UPDATE SET
            username_raw = COALESCE(excluded.username_raw, users.username_raw),
            username_norm = COALESCE(excluded.username_norm, users.username_norm),
            username_pid = COALESCE(excluded.username_pid, users.username_pid),
            external_profile_url = COALESCE(users.external_profile_url, excluded.external_profile_url),
            join_date = COALESCE(users.join_date, excluded.join_date)
        """,
        (
            platform,
            user_platform_id,
            username_raw if persist_usernames else None,
            username_norm if persist_usernames else None,
            username_pid,
            external_profile_url,
            join_date,
        ),
    )
    cursor.execute(
        "SELECT user_pk FROM users WHERE platform = ? AND user_platform_id = ?",
        (platform, user_platform_id),
    )
    row = cursor.fetchone()
    if not row:
        raise RuntimeError("Unable to upsert/select user record.")
    return int(row[0])
