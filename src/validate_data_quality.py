from __future__ import annotations

import argparse
import json

from project_utils import connect_ro, resolve_db_path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run core data-quality checks for governance pipeline tables."
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="Path to SQLite database (default: project root eip_network.db or EIP_DB_PATH env var).",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Exit non-zero when any error-level checks fail.",
    )
    return parser.parse_args()


def fetch_scalar(db_connection, query: str, params: tuple = ()) -> int:
    cursor = db_connection.cursor()
    cursor.execute(query, params)
    row = cursor.fetchone()
    return int(row[0]) if row and row[0] is not None else 0


def main() -> None:
    args = parse_args()
    db_path = resolve_db_path(args.db_path)
    db_connection = connect_ro(db_path)

    checks = {
        "proposals_missing_status": fetch_scalar(
            db_connection,
            "SELECT COUNT(*) FROM proposals WHERE status IS NULL OR TRIM(status) = ''",
        ),
        "targets_pending": fetch_scalar(
            db_connection,
            "SELECT COUNT(*) FROM discussion_targets WHERE reachability_status = 'pending'",
        ),
        "targets_failed": fetch_scalar(
            db_connection,
            "SELECT COUNT(*) FROM discussion_targets WHERE reachability_status = 'failed'",
        ),
        "posts_missing_content_clean": fetch_scalar(
            db_connection,
            "SELECT COUNT(*) FROM posts WHERE content_clean IS NULL OR TRIM(content_clean) = ''",
        ),
        "posts_missing_user": fetch_scalar(
            db_connection,
            "SELECT COUNT(*) FROM posts WHERE user_pk IS NULL",
        ),
        "interactions_self_edges": fetch_scalar(
            db_connection,
            "SELECT COUNT(*) FROM interactions WHERE source_user_pk = target_user_pk",
        ),
        "interactions_missing_target_post_for_reply_quote": fetch_scalar(
            db_connection,
            """
            SELECT COUNT(*)
            FROM interactions
            WHERE interaction_type IN ('reply', 'quote')
                AND target_post_pk IS NULL
            """,
        ),
    }

    thread_post_coverage = fetch_scalar(
        db_connection,
        """
        SELECT COUNT(*)
        FROM (
            SELECT t.thread_pk
            FROM threads t
            LEFT JOIN posts p ON p.thread_pk = t.thread_pk
            GROUP BY t.thread_pk
            HAVING COUNT(p.post_pk) = 0
        )
        """,
    )
    checks["threads_with_zero_posts"] = thread_post_coverage

    db_connection.close()

    print("[validate_data_quality] Summary:")
    print(json.dumps(checks, indent=2, sort_keys=True))

    error_keys = [
        "proposals_missing_status",
        "posts_missing_user",
        "interactions_missing_target_post_for_reply_quote",
    ]
    has_errors = any(checks[key] > 0 for key in error_keys)

    if args.strict and has_errors:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
