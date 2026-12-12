from __future__ import annotations

import argparse
import glob
import json
import re
from pathlib import Path

from project_utils import (
    PROJECT_ROOT,
    connect_rw,
    create_timestamped_backup,
    map_status_to_binary,
    normalize_author_name,
    resolve_db_path,
    start_scrape_run,
    finish_scrape_run,
    classify_discussion_source,
    utc_now_iso,
)
from pseudonym_utils import (
    canonicalize_username_for_pid,
    get_pseudonym_key_from_env,
    pseudonymize_canonical_username,
)
from schema import apply_schema_v1


def extract_dependencies(requires_field: object) -> list[int]:
    if not requires_field:
        return []

    if isinstance(requires_field, list):
        raw_values = [str(item) for item in requires_field]
    else:
        raw_values = str(requires_field).split(",")

    cleaned: list[int] = []
    for value in raw_values:
        match = re.search(r"\d+", value)
        if match:
            cleaned.append(int(match.group()))
    return cleaned


def normalize_authors_field(authors_raw: object, *, secret_key: bytes) -> list[str]:
    if isinstance(authors_raw, list):
        values = [str(item) for item in authors_raw]
    elif authors_raw is None:
        values = []
    else:
        values = [str(authors_raw)]

    joined = ",".join(values)
    author_pids: list[str] = []
    seen: set[str] = set()
    for part in joined.split(","):
        name = normalize_author_name(part)
        if name:
            canonical = canonicalize_username_for_pid(name)
            if not canonical:
                continue
            author_pid = pseudonymize_canonical_username(canonical, secret_key)
            if author_pid not in seen:
                seen.add(author_pid)
                author_pids.append(author_pid)
    return author_pids


def to_glob_path(pattern: str) -> str:
    pattern_path = Path(pattern)
    if pattern_path.is_absolute():
        return str(pattern_path)
    return str((PROJECT_ROOT / pattern).resolve())


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Parse EIP/ERC frontmatter into canonical research schema tables."
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="Path to SQLite database (default: project root eip_network.db or EIP_DB_PATH env var).",
    )
    parser.add_argument(
        "--eip-glob",
        default="EIPs/EIPS/*.md",
        help="Glob pattern for EIP markdown files.",
    )
    parser.add_argument(
        "--erc-glob",
        default="ercs/ERCS/*.md",
        help="Glob pattern for ERC markdown files.",
    )
    parser.add_argument(
        "--append",
        action="store_true",
        help="Append/update records without clearing current technical tables first.",
    )
    parser.add_argument(
        "--skip-backup",
        action="store_true",
        help="Skip timestamped backup before writes.",
    )
    parser.add_argument(
        "--skip-migration",
        action="store_true",
        help="Skip automatic schema migration step.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    directories_to_scan = [
        ("EIP", to_glob_path(args.eip_glob)),
        ("ERC", to_glob_path(args.erc_glob)),
    ]
    matched_sources = [(source, sorted(glob.glob(pattern))) for source, pattern in directories_to_scan]
    if not any(files for _, files in matched_sources):
        raise SystemExit("No proposal Markdown files matched. Check --eip-glob and --erc-glob; database unchanged.")
    pseudonym_key = get_pseudonym_key_from_env("PSEUDONYM_KEY")

    try:
        import frontmatter
    except ImportError as exc:
        raise RuntimeError(
            "Missing dependency 'python-frontmatter'. Install requirements before running this script."
        ) from exc

    db_path = resolve_db_path(args.db_path)

    if not args.skip_backup:
        backup_path = create_timestamped_backup(db_path, "build_database")
        if backup_path:
            print(f"[backup] Created: {backup_path}")

    db_connection = connect_rw(db_path)

    if not args.skip_migration:
        apply_schema_v1(db_connection)

    run_id = start_scrape_run(
        db_connection,
        job_name="build_database",
        config_json=json.dumps(vars(args), sort_keys=True),
    )

    records_inserted = 0
    records_failed = 0

    try:
        cursor = db_connection.cursor()

        if not args.append:
            if cursor.execute("SELECT COUNT(*) FROM threads").fetchone()[0]:
                raise RuntimeError("Database already contains discussion threads. Use --append to refresh metadata safely.")
            cursor.execute("DELETE FROM proposal_authors")
            cursor.execute("DELETE FROM proposal_dependencies")
            cursor.execute("DELETE FROM discussion_targets WHERE linkage_method = 'proposal_frontmatter'")
            cursor.execute("DELETE FROM proposals")
            db_connection.commit()

        files_seen = 0
        proposals_loaded = 0
        author_links_loaded = 0
        dependencies_loaded = 0

        print("[build_database] Starting proposal parsing...")

        for repo_source, matched_files in matched_sources:
            if not matched_files:
                print(f"[warning] No files matched for {repo_source}.")

            for filepath in matched_files:
                files_seen += 1
                with open(filepath, "r", encoding="utf-8") as handle:
                    try:
                        post = frontmatter.load(handle)
                    except Exception:
                        records_failed += 1
                        continue

                metadata = post.metadata
                proposal_number = metadata.get("eip") or metadata.get("erc")
                if not proposal_number:
                    continue

                try:
                    proposal_number = int(proposal_number)
                except ValueError:
                    records_failed += 1
                    continue

                status = str(metadata.get("status", "Unknown"))
                discussion_url = metadata.get("discussions-to")
                discussion_url = str(discussion_url).strip() if discussion_url else None
                status_label = map_status_to_binary(status)

                cursor.execute(
                    """
                    INSERT INTO proposals (
                        proposal_number,
                        repo_source,
                        title,
                        status,
                        type,
                        category,
                        created_date,
                        discussion_url,
                        status_label_binary,
                        status_snapshot_date
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(proposal_number) DO UPDATE SET
                        repo_source = excluded.repo_source,
                        title = excluded.title,
                        status = excluded.status,
                        type = excluded.type,
                        category = excluded.category,
                        created_date = excluded.created_date,
                        discussion_url = excluded.discussion_url,
                        status_label_binary = excluded.status_label_binary,
                        status_snapshot_date = excluded.status_snapshot_date
                    """,
                    (
                        proposal_number,
                        repo_source,
                        str(metadata.get("title", "Unknown Title")),
                        status,
                        str(metadata.get("type", "Unknown")),
                        str(metadata.get("category", "None")),
                        str(metadata.get("created")) if metadata.get("created") else None,
                        discussion_url,
                        status_label,
                        utc_now_iso(),
                    ),
                )
                proposals_loaded += 1

                for author_pid in normalize_authors_field(metadata.get("author"), secret_key=pseudonym_key):
                    cursor.execute(
                        """
                        INSERT OR IGNORE INTO proposal_authors (
                            proposal_number,
                            author_name_raw,
                            author_name_norm,
                            source_file,
                            parse_confidence
                        )
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (
                            proposal_number,
                            author_pid,
                            author_pid,
                            filepath,
                            1.0,
                        ),
                    )
                    author_links_loaded += 1

                for depends_on in extract_dependencies(metadata.get("requires")):
                    cursor.execute(
                        """
                        INSERT OR IGNORE INTO proposal_dependencies (
                            proposal_number,
                            depends_on_proposal,
                            dependency_type
                        )
                        VALUES (?, ?, 'requires')
                        """,
                        (proposal_number, depends_on),
                    )
                    dependencies_loaded += 1

                if discussion_url:
                    cursor.execute(
                        """
                        INSERT OR IGNORE INTO discussion_targets (
                            proposal_number,
                            source_type,
                            discussion_url,
                            linkage_method,
                            linkage_confidence,
                            reachability_status,
                            last_checked_at
                        )
                        VALUES (?, ?, ?, 'proposal_frontmatter', 1.0, 'pending', ?)
                        """,
                        (
                            proposal_number,
                            classify_discussion_source(discussion_url),
                            discussion_url,
                            utc_now_iso(),
                        ),
                    )

        db_connection.commit()

        records_inserted = proposals_loaded + author_links_loaded + dependencies_loaded
        finish_scrape_run(
            db_connection,
            scrape_run_id=run_id,
            status="success",
            records_inserted=records_inserted,
            records_failed=records_failed,
        )

        print(
            "[build_database] Complete. "
            f"files_scanned={files_seen}, proposals_loaded={proposals_loaded}, "
            f"author_links_loaded={author_links_loaded}, dependencies_loaded={dependencies_loaded}, "
            f"failed_records={records_failed}, db={db_path}"
        )
    except Exception:
        db_connection.rollback()
        finish_scrape_run(
            db_connection,
            scrape_run_id=run_id,
            status="failed",
            records_inserted=records_inserted,
            records_failed=records_failed + 1,
        )
        raise
    finally:
        db_connection.close()


if __name__ == "__main__":
    main()
