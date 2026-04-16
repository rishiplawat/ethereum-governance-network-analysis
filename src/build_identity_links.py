from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from identity_resolution_utils import (
    make_author_pid_key,
    make_user_pid_key,
    normalize_pid,
    parse_user_pid_key,
)
from project_utils import (
    PROJECT_ROOT,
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
        description="Build identity links using exact PID matching only (author_pid <-> user_pid)."
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="Path to SQLite database (default: project root eip_network.db or EIP_DB_PATH env var).",
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="Clear existing identity tables before rebuilding links.",
    )
    parser.add_argument(
        "--qa-output-dir",
        default="analysis_outputs/identity_resolution",
        help="Directory for QA artifacts.",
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
    # Backward-compatibility flags from previous heuristic version (ignored).
    parser.add_argument("--alias-file", default=None)
    parser.add_argument("--auto-threshold", type=float, default=1.0)
    parser.add_argument("--review-threshold", type=float, default=1.0)
    parser.add_argument("--min-margin", type=float, default=0.0)
    parser.add_argument("--max-pending-per-author", type=int, default=0)
    parser.add_argument("--export-review-csv", default=None)
    parser.add_argument("--apply-review-csv", default=None)
    parser.add_argument("--reviewer", default="pid_exact")
    return parser.parse_args()


def ensure_identity(db_connection, canonical_name: str) -> int:
    cursor = db_connection.cursor()
    cursor.execute(
        """
        INSERT INTO identities (canonical_name, identity_status)
        VALUES (?, 'active')
        ON CONFLICT(canonical_name) DO NOTHING
        """,
        (canonical_name,),
    )
    cursor.execute(
        "SELECT identity_id FROM identities WHERE canonical_name = ? ORDER BY identity_id ASC LIMIT 1",
        (canonical_name,),
    )
    row = cursor.fetchone()
    if not row:
        raise RuntimeError(f"Unable to create/select identity: {canonical_name}")
    return int(row[0])


def upsert_identity_link(
    db_connection,
    *,
    identity_id: int,
    key: str,
    confidence_score: float,
    method: str,
    review_state: str,
    evidence: dict[str, Any],
) -> None:
    cursor = db_connection.cursor()
    cursor.execute(
        """
        INSERT INTO identity_links (
            identity_id,
            user_platform_id_or_author_key,
            confidence_score,
            method,
            evidence_json,
            review_state,
            reviewer,
            reviewed_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(identity_id, user_platform_id_or_author_key)
        DO UPDATE SET
            confidence_score = excluded.confidence_score,
            method = excluded.method,
            evidence_json = excluded.evidence_json,
            review_state = excluded.review_state,
            reviewer = excluded.reviewer,
            reviewed_at = excluded.reviewed_at
        """,
        (
            int(identity_id),
            key,
            float(confidence_score),
            method,
            json.dumps(evidence, sort_keys=True),
            review_state,
            method,
            utc_now_iso(),
        ),
    )


def fetch_user_pids(db_connection) -> set[str]:
    cursor = db_connection.cursor()
    cursor.execute(
        """
        SELECT DISTINCT username_pid
        FROM users
        WHERE username_pid IS NOT NULL
          AND TRIM(username_pid) <> ''
        """
    )
    values = set()
    for (pid,) in cursor.fetchall():
        normalized = normalize_pid(pid)
        if normalized:
            values.add(normalized)
    return values


def fetch_author_pids(db_connection) -> set[str]:
    cursor = db_connection.cursor()
    cursor.execute(
        """
        SELECT author_name_norm, author_name_raw
        FROM proposal_authors
        """
    )
    values = set()
    for author_name_norm, author_name_raw in cursor.fetchall():
        normalized = normalize_pid(author_name_norm) or normalize_pid(author_name_raw)
        if normalized:
            values.add(normalized)
    return values


def existing_identity_by_pid(db_connection) -> dict[str, int]:
    cursor = db_connection.cursor()
    cursor.execute(
        """
        SELECT identity_id, user_platform_id_or_author_key
        FROM identity_links
        WHERE review_state = 'approved'
          AND (
              user_platform_id_or_author_key LIKE 'user_pid:%'
              OR user_platform_id_or_author_key LIKE 'author_pid:%'
          )
        """
    )
    mapping: dict[str, int] = {}
    for identity_id, key in cursor.fetchall():
        key_str = str(key)
        pid = ""
        if key_str.startswith("user_pid:"):
            pid = parse_user_pid_key(key_str) or ""
        elif key_str.startswith("author_pid:"):
            pid = normalize_pid(key_str.split(":", 1)[1])
        if pid and pid not in mapping:
            mapping[pid] = int(identity_id)
    return mapping


def normalize_identity_canonical_names(db_connection) -> None:
    cursor = db_connection.cursor()
    cursor.execute(
        """
        SELECT i.identity_id, l.user_platform_id_or_author_key
        FROM identities i
        LEFT JOIN identity_links l ON l.identity_id = i.identity_id
        """
    )
    identity_to_pids: dict[int, set[str]] = {}
    for identity_id, key in cursor.fetchall():
        if key is None:
            continue
        key_str = str(key)
        pid = ""
        if key_str.startswith("user_pid:"):
            pid = parse_user_pid_key(key_str) or ""
        elif key_str.startswith("author_pid:"):
            pid = normalize_pid(key_str.split(":", 1)[1])
        if pid:
            identity_to_pids.setdefault(int(identity_id), set()).add(pid)

    for identity_id, pid_set in identity_to_pids.items():
        if len(pid_set) == 1:
            canonical_name = next(iter(pid_set))
        else:
            canonical_name = f"cluster_{identity_id}"
        cursor.execute(
            "UPDATE identities SET canonical_name = ?, identity_status = 'active' WHERE identity_id = ?",
            (canonical_name, int(identity_id)),
        )


def main() -> None:
    args = parse_args()
    db_path = resolve_db_path(args.db_path)
    qa_output_dir = Path(args.qa_output_dir)
    if not qa_output_dir.is_absolute():
        qa_output_dir = (PROJECT_ROOT / qa_output_dir).resolve()
    qa_output_dir.mkdir(parents=True, exist_ok=True)

    if not args.skip_backup:
        backup_path = create_timestamped_backup(db_path, "build_identity_links")
        if backup_path:
            print(f"[backup] Created: {backup_path}")

    db_connection = connect_rw(db_path)
    if not args.skip_migration:
        apply_schema_v1(db_connection)

    run_id = start_scrape_run(
        db_connection,
        job_name="build_identity_links",
        config_json=json.dumps(vars(args), sort_keys=True),
    )

    inserted_or_updated = 0
    failed = 0
    try:
        cursor = db_connection.cursor()
        if args.refresh:
            cursor.execute("DELETE FROM identity_links")
            cursor.execute("DELETE FROM identities")
            db_connection.commit()

        if args.apply_review_csv or args.export_review_csv:
            print(
                "[build_identity_links] Note: review CSV workflow is deprecated in PID-exact mode and ignored."
            )

        user_pids = fetch_user_pids(db_connection)
        author_pids = fetch_author_pids(db_connection)
        matched_pids = sorted(user_pids.intersection(author_pids))
        existing_map = existing_identity_by_pid(db_connection)

        for pid in matched_pids:
            identity_id = existing_map.get(pid)
            if identity_id is None:
                identity_id = ensure_identity(db_connection, canonical_name=pid)
                existing_map[pid] = int(identity_id)

            evidence = {
                "pid": pid,
                "match_type": "exact_pid",
            }
            author_key = make_author_pid_key(pid)
            user_key = make_user_pid_key(pid)
            upsert_identity_link(
                db_connection,
                identity_id=int(identity_id),
                key=author_key,
                confidence_score=1.0,
                method="pid_exact",
                review_state="approved",
                evidence=evidence,
            )
            upsert_identity_link(
                db_connection,
                identity_id=int(identity_id),
                key=user_key,
                confidence_score=1.0,
                method="pid_exact",
                review_state="approved",
                evidence=evidence,
            )
            inserted_or_updated += 2

        normalize_identity_canonical_names(db_connection)
        db_connection.commit()

        summary_payload = {
            "generated_at": utc_now_iso(),
            "db_path": str(db_path),
            "qa_output_dir": str(qa_output_dir),
            "mode": "exact_pid_only",
            "counts": {
                "user_pid_count": int(len(user_pids)),
                "author_pid_count": int(len(author_pids)),
                "matched_pid_count": int(len(matched_pids)),
                "inserted_or_updated_links": int(inserted_or_updated),
            },
        }
        (qa_output_dir / "identity_linking_run_summary.json").write_text(
            json.dumps(summary_payload, indent=2),
            encoding="utf-8",
        )

        finish_scrape_run(
            db_connection,
            scrape_run_id=run_id,
            status="success",
            records_inserted=int(inserted_or_updated),
            records_failed=0,
        )
        print(
            "[build_identity_links] Complete. mode=exact_pid_only matched_pid_count={m} inserted_or_updated={n}".format(
                m=len(matched_pids),
                n=inserted_or_updated,
            )
        )
    except Exception:
        failed = 1
        db_connection.rollback()
        finish_scrape_run(
            db_connection,
            scrape_run_id=run_id,
            status="failed",
            records_inserted=int(inserted_or_updated),
            records_failed=failed,
        )
        raise
    finally:
        db_connection.close()


if __name__ == "__main__":
    main()
