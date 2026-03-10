from __future__ import annotations

import argparse
import json

from project_utils import (
    connect_rw,
    create_timestamped_backup,
    finish_scrape_run,
    resolve_db_path,
    start_scrape_run,
)
from schema import apply_schema_v1
from scrape_one_thread import scrape_magicians_thread


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Mass scrape Ethereum Magicians threads from discussion_targets queue."
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="Path to SQLite database (default: project root eip_network.db or EIP_DB_PATH env var).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=100,
        help="Maximum number of queued threads to scrape in this run.",
    )
    parser.add_argument(
        "--max-retries",
        type=int,
        default=5,
        help="Maximum retries for HTTP requests.",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=float,
        default=30.0,
        help="Per-request timeout in seconds.",
    )
    parser.add_argument(
        "--request-delay",
        type=float,
        default=1.0,
        help="Delay between paginated batch requests.",
    )
    parser.add_argument(
        "--include-failed",
        action="store_true",
        help="Include previously failed targets in this run.",
    )
    parser.add_argument(
        "--skip-backup",
        action="store_true",
        help="Skip timestamped backup before writes.",
    )
    parser.add_argument(
        "--skip-migration",
        action="store_true",
        help="Skip automatic schema migration before scraping.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    db_path = resolve_db_path(args.db_path)

    if not args.skip_backup:
        backup_path = create_timestamped_backup(db_path, "mass_scrape_magicians")
        if backup_path:
            print(f"[backup] Created: {backup_path}")

    db_connection = connect_rw(db_path)
    if not args.skip_migration:
        apply_schema_v1(db_connection)

    run_id = start_scrape_run(
        db_connection,
        job_name="mass_scrape_magicians",
        config_json=json.dumps(vars(args), sort_keys=True),
    )

    inserted_total = 0
    failed_total = 0
    scraped_threads = 0

    try:
        cursor = db_connection.cursor()
        if args.include_failed:
            cursor.execute(
                """
                SELECT target_id, proposal_number, discussion_url
                FROM discussion_targets
                WHERE source_type = 'magicians'
                    AND reachability_status IN ('pending', 'failed')
                ORDER BY proposal_number ASC
                LIMIT ?
                """,
                (args.limit,),
            )
        else:
            cursor.execute(
                """
                SELECT target_id, proposal_number, discussion_url
                FROM discussion_targets
                WHERE source_type = 'magicians'
                    AND reachability_status = 'pending'
                ORDER BY proposal_number ASC
                LIMIT ?
                """,
                (args.limit,),
            )
        targets = cursor.fetchall()

        print(f"[mass_scrape] Targets selected: {len(targets)}")

        for target_id, proposal_number, discussion_url in targets:
            try:
                result = scrape_magicians_thread(
                    db_connection,
                    target_url=discussion_url,
                    proposal_number=int(proposal_number),
                    max_retries=args.max_retries,
                    timeout_seconds=args.timeout_seconds,
                    request_delay=args.request_delay,
                    scrape_run_id=run_id,
                )
                scraped_threads += 1
                inserted_total += result["posts_inserted"] + result["interactions_inserted"]
                print(
                    f"[mass_scrape] proposal={proposal_number} thread={result['thread_id']} "
                    f"posts={result['posts_inserted']} interactions={result['interactions_inserted']}"
                )
            except Exception as exc:
                failed_total += 1
                cursor.execute(
                    """
                    UPDATE discussion_targets
                    SET reachability_status = 'failed',
                        last_checked_at = DATETIME('now'),
                        notes = ?
                    WHERE target_id = ?
                    """,
                    (f"error:{exc}", target_id),
                )
                db_connection.commit()
                print(f"[mass_scrape] Failed proposal={proposal_number} url={discussion_url}: {exc}")

        finish_scrape_run(
            db_connection,
            scrape_run_id=run_id,
            status="success" if failed_total == 0 else "failed",
            records_inserted=inserted_total,
            records_failed=failed_total,
        )
    except Exception:
        finish_scrape_run(
            db_connection,
            scrape_run_id=run_id,
            status="failed",
            records_inserted=inserted_total,
            records_failed=failed_total + 1,
        )
        raise
    finally:
        db_connection.close()

    print(
        f"[mass_scrape] Complete. scraped_threads={scraped_threads}, "
        f"inserted_records={inserted_total}, failed_targets={failed_total}"
    )


if __name__ == "__main__":
    main()
