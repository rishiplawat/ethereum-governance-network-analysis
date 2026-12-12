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
from schema import apply_schema_v1, reset_social_layer


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Ensure canonical schema and optionally reset social-layer data for a clean scrape run."
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="Path to SQLite database (default: project root eip_network.db or EIP_DB_PATH env var).",
    )
    parser.add_argument(
        "--skip-backup",
        action="store_true",
        help="Skip timestamped backup before reset.",
    )
    parser.add_argument(
        "--skip-reset",
        action="store_true",
        help="Apply schema only, keep current social data.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    db_path = resolve_db_path(args.db_path)

    if not args.skip_backup:
        backup_path = create_timestamped_backup(db_path, "phase2_setup")
        if backup_path:
            print(f"[backup] Created: {backup_path}")

    db_connection = connect_rw(db_path)
    apply_schema_v1(db_connection)

    run_id = start_scrape_run(
        db_connection,
        job_name="phase2_setup",
        config_json=json.dumps(vars(args), sort_keys=True),
    )

    try:
        if not args.skip_reset:
            reset_social_layer(db_connection)

        finish_scrape_run(
            db_connection,
            scrape_run_id=run_id,
            status="success",
            records_inserted=0,
            records_failed=0,
        )
    except Exception:
        finish_scrape_run(
            db_connection,
            scrape_run_id=run_id,
            status="failed",
            records_inserted=0,
            records_failed=1,
        )
        raise
    finally:
        db_connection.close()

    if args.skip_reset:
        print(f"[phase2_setup] Schema ensured without reset: {db_path}")
    else:
        print(f"[phase2_setup] Schema ensured and social layer reset: {db_path}")


if __name__ == "__main__":
    main()
