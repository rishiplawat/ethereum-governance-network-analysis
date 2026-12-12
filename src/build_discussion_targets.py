from __future__ import annotations

import argparse
import json

from project_utils import (
    classify_discussion_source,
    connect_rw,
    create_timestamped_backup,
    finish_scrape_run,
    resolve_db_path,
    start_scrape_run,
    utc_now_iso,
)
from schema import apply_schema_v1


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build and refresh discussion target queue from proposals table."
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="Path to SQLite database (default: project root eip_network.db or EIP_DB_PATH env var).",
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="Delete existing proposal_frontmatter targets before rebuilding.",
    )
    parser.add_argument(
        "--skip-backup",
        action="store_true",
        help="Skip timestamped backup before writes.",
    )
    parser.add_argument(
        "--skip-migration",
        action="store_true",
        help="Skip automatic schema migration.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    db_path = resolve_db_path(args.db_path)

    if not args.skip_backup:
        backup_path = create_timestamped_backup(db_path, "build_discussion_targets")
        if backup_path:
            print(f"[backup] Created: {backup_path}")

    db_connection = connect_rw(db_path)
    if not args.skip_migration:
        apply_schema_v1(db_connection)

    run_id = start_scrape_run(
        db_connection,
        job_name="build_discussion_targets",
        config_json=json.dumps(vars(args), sort_keys=True),
    )

    inserted = 0
    failed = 0
    try:
        cursor = db_connection.cursor()
        if args.refresh:
            cursor.execute("DELETE FROM discussion_targets WHERE linkage_method = 'proposal_frontmatter'")

        cursor.execute(
            """
            SELECT proposal_number, discussion_url
            FROM proposals
            WHERE discussion_url IS NOT NULL
                AND TRIM(discussion_url) != ''
            """
        )
        rows = cursor.fetchall()

        for proposal_number, discussion_url in rows:
            try:
                source_type = classify_discussion_source(discussion_url)
                cursor.execute(
                    """
                    INSERT INTO discussion_targets (
                        proposal_number,
                        source_type,
                        discussion_url,
                        linkage_method,
                        linkage_confidence,
                        reachability_status,
                        last_checked_at
                    )
                    VALUES (?, ?, ?, 'proposal_frontmatter', 1.0, 'pending', ?)
                    ON CONFLICT (proposal_number, discussion_url)
                    DO UPDATE SET
                        source_type = excluded.source_type,
                        linkage_method = excluded.linkage_method,
                        linkage_confidence = excluded.linkage_confidence
                    """,
                    (
                        int(proposal_number),
                        source_type,
                        discussion_url,
                        utc_now_iso(),
                    ),
                )
                inserted += 1
            except Exception:
                failed += 1

        db_connection.commit()
        finish_scrape_run(
            db_connection,
            scrape_run_id=run_id,
            status="success",
            records_inserted=inserted,
            records_failed=failed,
        )
    except Exception:
        finish_scrape_run(
            db_connection,
            scrape_run_id=run_id,
            status="failed",
            records_inserted=inserted,
            records_failed=failed + 1,
        )
        raise
    finally:
        db_connection.close()

    print(f"[build_discussion_targets] Complete. inserted_or_updated={inserted}, failed={failed}")


if __name__ == "__main__":
    main()
