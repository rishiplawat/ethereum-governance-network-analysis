from __future__ import annotations

import argparse
import json
from pathlib import Path

from project_utils import PROJECT_ROOT, connect_rw, create_timestamped_backup, resolve_db_path, utc_now_iso
from pseudonym_utils import (
    canonicalize_username_for_pid,
    get_pseudonym_key_from_env,
    pseudonymize_canonical_username,
    select_username_source,
)
from schema import ensure_users_username_pid_column


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Add users.username_pid and backfill a deterministic pseudonym test batch."
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="Path to SQLite database (default: project root eip_network.db or EIP_DB_PATH env var).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=400,
        help="Number of users rows to include in the test batch.",
    )
    parser.add_argument(
        "--offset",
        type=int,
        default=0,
        help="Offset into users table when selecting the test batch.",
    )
    parser.add_argument(
        "--summary-path",
        default="analysis_outputs/privacy/username_pid_test_summary.json",
        help="Path for JSON summary artifact.",
    )
    parser.add_argument(
        "--sample-path",
        default="analysis_outputs/privacy/username_pid_test_rows.csv",
        help="Path for non-sensitive sample output (user_pk + username_pid only).",
    )
    parser.add_argument(
        "--skip-backup",
        action="store_true",
        help="Skip timestamped backup before writes.",
    )
    return parser.parse_args()


def resolve_output_path(path_like: str) -> Path:
    path = Path(path_like)
    if path.is_absolute():
        return path
    return (PROJECT_ROOT / path).resolve()


def write_sample_csv(sample_path: Path, rows: list[dict[str, object]]) -> None:
    sample_path.parent.mkdir(parents=True, exist_ok=True)
    with sample_path.open("w", encoding="utf-8", newline="") as handle:
        handle.write("user_pk,username_pid,source_field\n")
        for row in rows:
            handle.write(f"{row['user_pk']},{row['username_pid']},{row['source_field']}\n")


def main() -> None:
    args = parse_args()
    db_path = resolve_db_path(args.db_path)
    summary_path = resolve_output_path(args.summary_path)
    sample_path = resolve_output_path(args.sample_path)

    secret_key = get_pseudonym_key_from_env("PSEUDONYM_KEY")

    if not args.skip_backup:
        backup_path = create_timestamped_backup(db_path, "backfill_username_pid")
        if backup_path:
            print(f"[backup] Created: {backup_path}")

    db_connection = connect_rw(db_path)
    cursor = db_connection.cursor()
    try:
        column_added = ensure_users_username_pid_column(db_connection)

        cursor.execute(
            """
            SELECT user_pk, username_norm, username_raw
            FROM users
            ORDER BY user_pk
            LIMIT ? OFFSET ?
            """,
            (args.limit, args.offset),
        )
        selected_rows = cursor.fetchall()

        update_rows: list[tuple[str, int]] = []
        sample_rows: list[dict[str, object]] = []
        canonical_values: list[str] = []
        pseudonyms: list[str] = []

        rows_without_source = 0
        rows_from_norm = 0
        rows_from_raw = 0

        for user_pk, username_norm, username_raw in selected_rows:
            source_value, source_field = select_username_source(username_norm, username_raw)
            if source_value is None:
                rows_without_source += 1
                continue

            canonical_username = canonicalize_username_for_pid(source_value)
            if canonical_username == "":
                rows_without_source += 1
                continue

            if source_field == "username_norm":
                rows_from_norm += 1
            elif source_field == "username_raw":
                rows_from_raw += 1

            username_pid = pseudonymize_canonical_username(canonical_username, secret_key)
            update_rows.append((username_pid, int(user_pk)))
            sample_rows.append(
                {
                    "user_pk": int(user_pk),
                    "username_pid": username_pid,
                    "source_field": source_field,
                }
            )
            canonical_values.append(canonical_username)
            pseudonyms.append(username_pid)

        if update_rows:
            cursor.executemany(
                "UPDATE users SET username_pid = ? WHERE user_pk = ?",
                update_rows,
            )
        db_connection.commit()

        pid_to_canonicals: dict[str, set[str]] = {}
        for canonical_username, username_pid in zip(canonical_values, pseudonyms):
            pid_to_canonicals.setdefault(username_pid, set()).add(canonical_username)

        collision_pid_count = sum(1 for values in pid_to_canonicals.values() if len(values) > 1)
        collision_pair_count = sum(
            (len(values) * (len(values) - 1)) // 2 for values in pid_to_canonicals.values() if len(values) > 1
        )

        summary = {
            "generated_at": utc_now_iso(),
            "db_path": str(db_path),
            "batch_limit": int(args.limit),
            "batch_offset": int(args.offset),
            "users_column_added": bool(column_added),
            "rows_selected": int(len(selected_rows)),
            "rows_updated": int(len(update_rows)),
            "rows_without_username_source": int(rows_without_source),
            "rows_using_username_norm": int(rows_from_norm),
            "rows_using_username_raw_fallback": int(rows_from_raw),
            "distinct_source_usernames": int(len(set(canonical_values))),
            "distinct_pseudonyms": int(len(set(pseudonyms))),
            "collision_pid_count": int(collision_pid_count),
            "collision_pair_count": int(collision_pair_count),
            "algorithm": {
                "canonicalization": ["NFKC", "strip", "lowercase", "remove-leading-@"],
                "digest": "HMAC-SHA256(secret_key, canonical_username)",
                "digest_bytes_used": 10,
                "encoding": "Base32 no padding",
                "encoded_chars_used": 16,
                "prefix": "usr_",
            },
        }

        summary_path.parent.mkdir(parents=True, exist_ok=True)
        summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        write_sample_csv(sample_path, sample_rows)

        print(
            "[backfill_username_pid] Complete. rows_selected={rows_selected} rows_updated={rows_updated} "
            "distinct_source={distinct_source} distinct_pid={distinct_pid} collisions={collisions}".format(
                rows_selected=summary["rows_selected"],
                rows_updated=summary["rows_updated"],
                distinct_source=summary["distinct_source_usernames"],
                distinct_pid=summary["distinct_pseudonyms"],
                collisions=summary["collision_pid_count"],
            )
        )
        print(f"[backfill_username_pid] Summary: {summary_path}")
        print(f"[backfill_username_pid] Sample:  {sample_path}")
    finally:
        db_connection.close()


if __name__ == "__main__":
    main()
