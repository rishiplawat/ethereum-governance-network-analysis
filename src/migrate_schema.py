from __future__ import annotations

import argparse

from project_utils import connect_rw, create_timestamped_backup, resolve_db_path
from schema import SCHEMA_VERSION, apply_schema_v1


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Apply canonical schema migration for the Ethereum governance research pipeline."
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="Path to SQLite database (default: project root eip_network.db or EIP_DB_PATH env var).",
    )
    parser.add_argument(
        "--skip-backup",
        action="store_true",
        help="Skip timestamped backup before applying migration.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Force re-application even if migration version already exists.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    db_path = resolve_db_path(args.db_path)

    if not args.skip_backup:
        backup_path = create_timestamped_backup(db_path, "migrate_schema")
        if backup_path:
            print(f"[backup] Created: {backup_path}")

    db_connection = connect_rw(db_path)
    changed = apply_schema_v1(db_connection, force=args.force)
    db_connection.close()

    if changed:
        print(f"[migrate_schema] Applied migration {SCHEMA_VERSION} to {db_path}")
    else:
        print(f"[migrate_schema] Migration {SCHEMA_VERSION} already applied for {db_path}")


if __name__ == "__main__":
    main()
