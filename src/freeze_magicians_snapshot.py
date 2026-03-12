from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from project_utils import connect_ro, create_timestamped_backup, resolve_db_path, utc_now_iso


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Freeze a Magicians dataset snapshot with DB backup and manifest."
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="Path to SQLite database (default: project root eip_network.db or EIP_DB_PATH env var).",
    )
    parser.add_argument(
        "--output-dir",
        default="snapshots",
        help="Directory for snapshot manifest files (default: snapshots/ under project root).",
    )
    parser.add_argument(
        "--label",
        default="magicians_pre_github",
        help="Human-readable snapshot label.",
    )
    parser.add_argument(
        "--skip-backup",
        action="store_true",
        help="Skip timestamped backup creation.",
    )
    return parser.parse_args()


def fetch_scalar(db_connection, query: str, params: tuple[Any, ...] = ()) -> int:
    cursor = db_connection.cursor()
    cursor.execute(query, params)
    row = cursor.fetchone()
    return int(row[0]) if row and row[0] is not None else 0


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def safe_label(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", value.strip()) or "snapshot"


def build_manifest(db_path: Path, snapshot_label: str) -> dict[str, Any]:
    db_connection = connect_ro(db_path)
    try:
        cursor = db_connection.cursor()

        interaction_type_counts: dict[str, int] = {}
        cursor.execute(
            """
            SELECT interaction_type, COUNT(*)
            FROM interactions
            WHERE platform = 'magicians'
            GROUP BY interaction_type
            ORDER BY interaction_type
            """
        )
        for interaction_type, count in cursor.fetchall():
            interaction_type_counts[str(interaction_type)] = int(count)

        target_status_counts: dict[str, int] = {}
        cursor.execute(
            """
            SELECT reachability_status, COUNT(*)
            FROM discussion_targets
            WHERE source_type = 'magicians'
            GROUP BY reachability_status
            ORDER BY reachability_status
            """
        )
        for status, count in cursor.fetchall():
            target_status_counts[str(status)] = int(count)

        source_queue_counts: list[dict[str, Any]] = []
        cursor.execute(
            """
            SELECT source_type, reachability_status, COUNT(*)
            FROM discussion_targets
            GROUP BY source_type, reachability_status
            ORDER BY source_type, reachability_status
            """
        )
        for source_type, status, count in cursor.fetchall():
            source_queue_counts.append(
                {
                    "source_type": str(source_type),
                    "reachability_status": str(status),
                    "count": int(count),
                }
            )

        recent_runs: list[dict[str, Any]] = []
        cursor.execute(
            """
            SELECT scrape_run_id, job_name, started_at, ended_at, status, records_inserted, records_failed
            FROM scrape_runs
            WHERE job_name IN ('mass_scrape_magicians', 'scrape_one_thread')
            ORDER BY scrape_run_id DESC
            LIMIT 20
            """
        )
        for row in cursor.fetchall():
            recent_runs.append(
                {
                    "scrape_run_id": int(row[0]),
                    "job_name": row[1],
                    "started_at": row[2],
                    "ended_at": row[3],
                    "status": row[4],
                    "records_inserted": int(row[5] or 0),
                    "records_failed": int(row[6] or 0),
                }
            )

        manifest = {
            "manifest_version": 1,
            "snapshot_label": snapshot_label,
            "created_at": utc_now_iso(),
            "database": {
                "path": str(db_path),
                "size_bytes": db_path.stat().st_size,
                "sha256": sha256_file(db_path),
            },
            "magicians_counts": {
                "threads": fetch_scalar(
                    db_connection, "SELECT COUNT(*) FROM threads WHERE platform = 'magicians'"
                ),
                "posts": fetch_scalar(
                    db_connection, "SELECT COUNT(*) FROM posts WHERE platform = 'magicians'"
                ),
                "users": fetch_scalar(
                    db_connection, "SELECT COUNT(*) FROM users WHERE platform = 'magicians'"
                ),
                "interactions": fetch_scalar(
                    db_connection, "SELECT COUNT(*) FROM interactions WHERE platform = 'magicians'"
                ),
            },
            "magicians_interaction_type_counts": interaction_type_counts,
            "magicians_target_status_counts": target_status_counts,
            "qa_snapshot": {
                "threads_with_zero_posts": fetch_scalar(
                    db_connection,
                    """
                    SELECT COUNT(*)
                    FROM (
                        SELECT t.thread_pk
                        FROM threads t
                        LEFT JOIN posts p ON p.thread_pk = t.thread_pk
                        WHERE t.platform = 'magicians'
                        GROUP BY t.thread_pk
                        HAVING COUNT(p.post_pk) = 0
                    )
                    """,
                ),
                "posts_missing_user": fetch_scalar(
                    db_connection,
                    "SELECT COUNT(*) FROM posts WHERE platform = 'magicians' AND user_pk IS NULL",
                ),
                "posts_missing_content_clean": fetch_scalar(
                    db_connection,
                    """
                    SELECT COUNT(*)
                    FROM posts
                    WHERE platform = 'magicians'
                      AND (content_clean IS NULL OR TRIM(content_clean) = '')
                    """,
                ),
                "reply_quote_interactions_missing_target_post": fetch_scalar(
                    db_connection,
                    """
                    SELECT COUNT(*)
                    FROM interactions
                    WHERE platform = 'magicians'
                      AND interaction_type IN ('reply', 'quote')
                      AND target_post_pk IS NULL
                    """,
                ),
            },
            "discussion_target_queue_status": source_queue_counts,
            "recent_magicians_scrape_runs": recent_runs,
        }
        return manifest
    finally:
        db_connection.close()


def main() -> None:
    args = parse_args()
    db_path = resolve_db_path(args.db_path)
    if not db_path.exists():
        raise FileNotFoundError(f"Database not found: {db_path}")

    backup_path = None
    if not args.skip_backup:
        backup_path = create_timestamped_backup(db_path, "freeze_magicians_snapshot")

    output_dir = Path(args.output_dir)
    if not output_dir.is_absolute():
        output_dir = (PROJECT_ROOT / output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    label = safe_label(args.label)
    manifest = build_manifest(db_path, args.label)
    manifest["backup_path"] = str(backup_path) if backup_path else None

    timestamp = utc_now_iso().replace(":", "").replace("-", "")
    manifest_path = output_dir / f"{timestamp}_{label}.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")

    print(f"[freeze_magicians_snapshot] backup={backup_path or 'skipped'}")
    print(f"[freeze_magicians_snapshot] manifest={manifest_path}")
    print(
        "[freeze_magicians_snapshot] magicians threads={threads} posts={posts} users={users} interactions={interactions}".format(
            **manifest["magicians_counts"]
        )
    )


if __name__ == "__main__":
    main()
