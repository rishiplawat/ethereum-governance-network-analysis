from __future__ import annotations

import argparse
import json
from typing import Any

from identity_resolution_utils import (
    make_author_key,
    make_author_pid_key,
    make_user_pid_key,
    normalize_pid,
    parse_user_key,
)
from project_utils import (
    connect_rw,
    create_timestamped_backup,
    resolve_db_path,
    utc_now_iso,
)
from pseudonym_utils import (
    canonicalize_username_for_pid,
    get_pseudonym_key_from_env,
    pseudonymize_canonical_username,
    pseudonymize_username,
    select_username_source,
)
from schema import apply_schema_v1


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Sanitize existing DB rows to PID-only identifiers (no stored usernames)."
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="Path to SQLite DB (default: project root eip_network.db or EIP_DB_PATH env var).",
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
    parser.add_argument(
        "--summary-path",
        default="analysis_outputs/privacy/pid_sanitization_summary.json",
        help="Path for JSON summary output.",
    )
    return parser.parse_args()


def pid_from_text(value: Any, *, secret_key: bytes) -> str:
    pid = normalize_pid(value)
    if pid:
        return pid
    if value is None:
        return ""
    canonical = canonicalize_username_for_pid(str(value))
    if not canonical:
        return ""
    return pseudonymize_canonical_username(canonical, secret_key)


def main() -> None:
    args = parse_args()
    db_path = resolve_db_path(args.db_path)
    secret_key = get_pseudonym_key_from_env("PSEUDONYM_KEY")

    if not args.skip_backup:
        backup_path = create_timestamped_backup(db_path, "sanitize_to_pid_only")
        if backup_path:
            print(f"[backup] Created: {backup_path}")

    db_connection = connect_rw(db_path)
    if not args.skip_migration:
        apply_schema_v1(db_connection)

    cursor = db_connection.cursor()
    summary: dict[str, Any] = {
        "generated_at": utc_now_iso(),
        "db_path": str(db_path),
    }

    # 1) Ensure users.username_pid and sanitize user table.
    cursor.execute(
        """
        SELECT user_pk, platform, user_platform_id, username_norm, username_raw, username_pid
        FROM users
        ORDER BY user_pk
        """
    )
    user_rows = cursor.fetchall()
    user_pid_by_pk: dict[int, str] = {}
    old_user_key_to_pid: dict[str, str] = {}
    users_pid_backfilled = 0
    users_platform_id_rewritten = 0
    users_name_cleared = 0

    for user_pk, platform, user_platform_id, username_norm, username_raw, username_pid in user_rows:
        pid = normalize_pid(username_pid)
        if not pid:
            source_value, _source_field = select_username_source(username_norm, username_raw)
            if source_value is None:
                source_value = f"{platform}:{user_platform_id}"
            pid = pid_from_text(source_value, secret_key=secret_key)
            if pid:
                users_pid_backfilled += 1
        if not pid:
            pid = pid_from_text(f"{platform}:{user_platform_id}:{user_pk}", secret_key=secret_key)

        user_pid_by_pk[int(user_pk)] = pid
        old_user_key_to_pid[f"user:{str(platform).strip().lower()}:{str(user_platform_id).strip()}"] = pid

        new_user_platform_id = str(user_platform_id)
        if (":" in str(user_platform_id)) or any(ch.isalpha() for ch in str(user_platform_id)):
            new_user_platform_id = f"pid:{pid}:{int(user_pk)}"
            users_platform_id_rewritten += 1

        cursor.execute(
            """
            UPDATE users
            SET username_pid = ?,
                user_platform_id = ?,
                username_raw = NULL,
                username_norm = NULL,
                external_profile_url = NULL
            WHERE user_pk = ?
            """,
            (pid, new_user_platform_id, int(user_pk)),
        )
        users_name_cleared += 1

    # 2) Sanitize proposal authors to PID-only values and capture old author-key mapping.
    cursor.execute(
        """
        SELECT proposal_author_id, proposal_number, author_name_raw, author_name_norm
        FROM proposal_authors
        ORDER BY proposal_author_id
        """
    )
    author_rows = cursor.fetchall()
    old_author_key_to_pid: dict[str, set[str]] = {}
    proposal_authors_rewritten = 0

    for proposal_author_id, proposal_number, author_name_raw, author_name_norm in author_rows:
        old_seed = author_name_norm or author_name_raw or ""
        old_author_key = make_author_key(old_seed)
        author_pid = pid_from_text(old_seed, secret_key=secret_key)
        if not author_pid:
            author_pid = pid_from_text(
                f"proposal:{proposal_number}:{proposal_author_id}",
                secret_key=secret_key,
            )
        old_author_key_to_pid.setdefault(old_author_key, set()).add(author_pid)

        cursor.execute(
            """
            UPDATE proposal_authors
            SET author_name_raw = ?,
                author_name_norm = ?
            WHERE proposal_author_id = ?
            """,
            (author_pid, author_pid, int(proposal_author_id)),
        )
        proposal_authors_rewritten += 1

    # 3) Convert mentioned_users_json into PID lists.
    cursor.execute(
        """
        SELECT post_pk, mentioned_users_json
        FROM posts
        WHERE mentioned_users_json IS NOT NULL
          AND TRIM(mentioned_users_json) <> ''
        """
    )
    post_rows = cursor.fetchall()
    mentions_rewritten = 0
    for post_pk, mentioned_users_json in post_rows:
        try:
            values = json.loads(mentioned_users_json)
        except Exception:
            values = []
        if not isinstance(values, list):
            values = []
        mention_pids = sorted(
            {
                pid
                for pid in (
                    pid_from_text(item, secret_key=secret_key) for item in values
                )
                if pid
            }
        )
        cursor.execute(
            "UPDATE posts SET mentioned_users_json = ? WHERE post_pk = ?",
            (json.dumps(mention_pids), int(post_pk)),
        )
        mentions_rewritten += 1

    # 4) Normalize denormalized user_platform_id fields on posts/interactions from user_pk joins.
    cursor.execute(
        """
        UPDATE posts
        SET user_platform_id = (
            SELECT u.user_platform_id FROM users u WHERE u.user_pk = posts.user_pk
        )
        WHERE user_pk IS NOT NULL
        """
    )
    cursor.execute(
        """
        UPDATE interactions
        SET source_user_platform_id = (
            SELECT u.user_platform_id FROM users u WHERE u.user_pk = interactions.source_user_pk
        ),
            target_user_platform_id = (
            SELECT u.user_platform_id FROM users u WHERE u.user_pk = interactions.target_user_pk
        )
        """
    )

    # 5) Migrate identity links to pid keys and remove old username/name keys.
    cursor.execute(
        """
        SELECT identity_link_id, identity_id, user_platform_id_or_author_key, confidence_score, method, review_state
        FROM identity_links
        ORDER BY identity_link_id
        """
    )
    identity_rows = cursor.fetchall()
    inserted_pid_links = 0

    for identity_link_id, identity_id, key, confidence_score, method, review_state in identity_rows:
        key_str = str(key)
        if key_str.startswith("author_pid:") or key_str.startswith("user_pid:"):
            continue

        if key_str.startswith("author:"):
            candidate_pids = sorted(old_author_key_to_pid.get(key_str, set()))
            for pid in candidate_pids:
                pid_key = make_author_pid_key(pid)
                if not pid_key:
                    continue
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
                        pid_key,
                        float(confidence_score),
                        "pid_migrated",
                        json.dumps({"from_key": "author_legacy", "pid": pid}, sort_keys=True),
                        review_state,
                        "pid_migration",
                        utc_now_iso(),
                    ),
                )
                inserted_pid_links += 1

        elif key_str.startswith("user:"):
            parsed = parse_user_key(key_str)
            if parsed:
                pid = old_user_key_to_pid.get(key_str, "")
                if pid:
                    pid_key = make_user_pid_key(pid)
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
                            pid_key,
                            float(confidence_score),
                            "pid_migrated",
                            json.dumps({"from_key": "user_legacy", "pid": pid}, sort_keys=True),
                            review_state,
                            "pid_migration",
                            utc_now_iso(),
                        ),
                    )
                    inserted_pid_links += 1

    cursor.execute(
        """
        DELETE FROM identity_links
        WHERE user_platform_id_or_author_key LIKE 'author:%'
           OR user_platform_id_or_author_key LIKE 'user:%'
        """
    )

    cursor.execute(
        """
        SELECT identity_id, user_platform_id_or_author_key
        FROM identity_links
        WHERE user_platform_id_or_author_key LIKE 'author_pid:%'
           OR user_platform_id_or_author_key LIKE 'user_pid:%'
        """
    )
    identity_pid_map: dict[int, set[str]] = {}
    for identity_id, key in cursor.fetchall():
        key_str = str(key)
        if key_str.startswith("author_pid:"):
            pid = normalize_pid(key_str.split(":", 1)[1])
        elif key_str.startswith("user_pid:"):
            pid = normalize_pid(key_str.split(":", 1)[1])
        else:
            pid = ""
        if pid:
            identity_pid_map.setdefault(int(identity_id), set()).add(pid)

    for identity_id, pid_set in identity_pid_map.items():
        canonical_name = sorted(pid_set)[0] if len(pid_set) == 1 else f"cluster_{identity_id}"
        cursor.execute(
            "UPDATE identities SET canonical_name = ?, identity_status = 'active' WHERE identity_id = ?",
            (canonical_name, int(identity_id)),
        )

    # Also remove evidence payload text remnants in remaining rows.
    cursor.execute(
        """
        UPDATE identity_links
        SET evidence_json = json_object('mode', 'pid_only')
        """
    )

    db_connection.commit()

    summary.update(
        {
            "users_pid_backfilled": int(users_pid_backfilled),
            "users_platform_id_rewritten": int(users_platform_id_rewritten),
            "users_name_cleared_rows": int(users_name_cleared),
            "proposal_authors_rewritten_rows": int(proposal_authors_rewritten),
            "posts_mentions_rewritten_rows": int(mentions_rewritten),
            "identity_links_pid_inserted_or_updated": int(inserted_pid_links),
        }
    )

    summary_path = args.summary_path
    from pathlib import Path

    summary_file = Path(summary_path)
    if not summary_file.is_absolute():
        summary_file = (db_path.parent / summary_file).resolve()
    summary_file.parent.mkdir(parents=True, exist_ok=True)
    summary_file.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    print(
        "[sanitize_to_pid_only] Complete. users={u} proposal_authors={a} identity_links_pid_updates={i}".format(
            u=summary["users_name_cleared_rows"],
            a=summary["proposal_authors_rewritten_rows"],
            i=summary["identity_links_pid_inserted_or_updated"],
        )
    )
    print(f"[sanitize_to_pid_only] Summary: {summary_file}")
    db_connection.close()


if __name__ == "__main__":
    main()
