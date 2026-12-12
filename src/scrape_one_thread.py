from __future__ import annotations

import argparse
import json
import re
import time
from typing import Any, Optional

from project_utils import (
    clean_cooked_html,
    connect_rw,
    create_timestamped_backup,
    ensure_user,
    extract_mentions,
    extract_quote_post_numbers,
    finish_scrape_run,
    normalize_username,
    record_raw_payload,
    resolve_db_path,
    start_scrape_run,
)
from pseudonym_utils import get_pseudonym_key_from_env, pseudonymize_username
from schema import apply_schema_v1


RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Scrape one Ethereum Magicians thread into canonical schema tables."
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="Path to SQLite database (default: project root eip_network.db or EIP_DB_PATH env var).",
    )
    parser.add_argument(
        "--target-url",
        default="https://ethereum-magicians.org/t/eip-1559-fee-market-change-for-eth-1-0-chain/2783",
        help="Ethereum Magicians thread URL.",
    )
    parser.add_argument(
        "--proposal-number",
        type=int,
        default=1559,
        help="Linked proposal number.",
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
        help="Delay between paginated post fetch batches.",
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


def chunker(seq: list[int], size: int) -> list[list[int]]:
    return [seq[pos : pos + size] for pos in range(0, len(seq), size)]


def extract_thread_id(target_url: str) -> Optional[int]:
    match = re.search(r"/t/[^/]+/(\d+)", target_url)
    if not match:
        match = re.search(r"/t/(\d+)", target_url)
    return int(match.group(1)) if match else None


def topic_json_url_from_target(target_url: str, thread_id: Optional[int]) -> str:
    if thread_id is not None:
        return f"https://ethereum-magicians.org/t/{thread_id}.json"

    normalized = target_url.strip()
    if normalized.endswith(".json"):
        return normalized
    return normalized.rstrip("/") + ".json"


def fetch_json_with_retries(
    session: Any,
    *,
    url: str,
    headers: dict[str, str],
    max_retries: int,
    timeout_seconds: float,
) -> tuple[int, dict]:
    import requests

    last_error = "Unknown error"
    for attempt in range(1, max_retries + 1):
        try:
            response = session.get(url, headers=headers, timeout=timeout_seconds)
        except requests.RequestException as exc:
            last_error = f"Request exception: {exc}"
            response = None
        else:
            if response.status_code == 200:
                try:
                    return response.status_code, response.json()
                except ValueError as exc:
                    last_error = f"JSON decode failed: {exc}"
            elif response.status_code in RETRYABLE_STATUS_CODES:
                last_error = f"Retryable HTTP status {response.status_code} for {url}"
            else:
                raise RuntimeError(f"Non-retryable HTTP status {response.status_code} for {url}")

        if attempt < max_retries:
            sleep_seconds = min(30, 2 ** (attempt - 1))
            time.sleep(sleep_seconds)

    raise RuntimeError(f"Failed after {max_retries} attempts: {last_error}")


def upsert_thread(
    db_connection,
    *,
    thread_id: int,
    proposal_number: int,
    target_url: str,
    topic_payload: dict,
    scrape_run_id: int,
    raw_id: int,
) -> int:
    cursor = db_connection.cursor()
    cursor.execute(
        """
        INSERT INTO threads (
            platform,
            thread_id,
            proposal_number,
            title,
            created_at,
            category,
            views,
            reply_count,
            url,
            scrape_run_id,
            raw_id
        )
        VALUES ('magicians', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(platform, thread_id) DO UPDATE SET
            proposal_number = excluded.proposal_number,
            title = excluded.title,
            created_at = excluded.created_at,
            category = excluded.category,
            views = excluded.views,
            reply_count = excluded.reply_count,
            url = excluded.url,
            scrape_run_id = excluded.scrape_run_id,
            raw_id = excluded.raw_id
        """,
        (
            str(thread_id),
            proposal_number,
            topic_payload.get("title"),
            topic_payload.get("created_at"),
            str(topic_payload.get("category_id")) if topic_payload.get("category_id") is not None else None,
            topic_payload.get("views"),
            topic_payload.get("reply_count"),
            target_url,
            scrape_run_id,
            raw_id,
        ),
    )
    cursor.execute(
        "SELECT thread_pk FROM threads WHERE platform = 'magicians' AND thread_id = ?",
        (str(thread_id),),
    )
    row = cursor.fetchone()
    if not row:
        raise RuntimeError("Unable to upsert/select thread.")
    return int(row[0])


def scrape_magicians_thread(
    db_connection,
    *,
    target_url: str,
    proposal_number: int,
    max_retries: int,
    timeout_seconds: float,
    request_delay: float,
    scrape_run_id: int,
) -> dict[str, int]:
    import requests

    headers = {"User-Agent": "Mozilla/5.0 (EIP-Governance-Research-Bot/1.0)"}
    session = requests.Session()
    pseudonym_key = get_pseudonym_key_from_env("PSEUDONYM_KEY")
    thread_id = extract_thread_id(target_url)
    base_url = topic_json_url_from_target(target_url, thread_id)
    status_code, topic_payload = fetch_json_with_retries(
        session,
        url=base_url,
        headers=headers,
        max_retries=max_retries,
        timeout_seconds=timeout_seconds,
    )

    if thread_id is None:
        inferred = topic_payload.get("id") or topic_payload.get("topic_id")
        if inferred is None:
            inferred = extract_thread_id(base_url)
        if inferred is None:
            raise ValueError(f"Unable to parse thread id from URL or payload: {target_url}")
        thread_id = int(inferred)
    topic_raw_id = record_raw_payload(
        db_connection,
        source_type="magicians_topic",
        source_url=base_url,
        http_status=status_code,
        payload=topic_payload,
        scrape_run_id=scrape_run_id,
    )

    thread_pk = upsert_thread(
        db_connection,
        thread_id=thread_id,
        proposal_number=proposal_number,
        target_url=target_url,
        topic_payload=topic_payload,
        scrape_run_id=scrape_run_id,
        raw_id=topic_raw_id,
    )

    cursor = db_connection.cursor()
    cursor.execute("DELETE FROM interactions WHERE thread_pk = ?", (thread_pk,))
    cursor.execute("DELETE FROM reactions WHERE post_pk IN (SELECT post_pk FROM posts WHERE thread_pk = ?)", (thread_pk,))
    cursor.execute("DELETE FROM posts WHERE thread_pk = ?", (thread_pk,))
    db_connection.commit()

    post_stream = topic_payload["post_stream"]
    all_post_ids = [int(pid) for pid in post_stream["stream"]]
    downloaded_posts = list(post_stream["posts"])
    downloaded_ids = {int(post["id"]) for post in downloaded_posts}
    missing_ids = [pid for pid in all_post_ids if pid not in downloaded_ids]

    for chunk in chunker(missing_ids, 20):
        chunk_url = f"https://ethereum-magicians.org/t/{thread_id}/posts.json?"
        chunk_url += "&".join([f"post_ids[]={post_id}" for post_id in chunk])
        time.sleep(request_delay)
        chunk_status, chunk_payload = fetch_json_with_retries(
            session,
            url=chunk_url,
            headers=headers,
            max_retries=max_retries,
            timeout_seconds=timeout_seconds,
        )
        record_raw_payload(
            db_connection,
            source_type="magicians_posts_batch",
            source_url=chunk_url,
            http_status=chunk_status,
            payload=chunk_payload,
            scrape_run_id=scrape_run_id,
        )
        downloaded_posts.extend(chunk_payload["post_stream"]["posts"])

    posts_by_id = {int(post["id"]): post for post in downloaded_posts}
    sorted_posts = sorted(posts_by_id.values(), key=lambda item: int(item["post_number"]))

    post_number_to_record: dict[int, dict[str, Any]] = {}
    username_to_user: dict[str, tuple[int, str]] = {}
    deferred_quote_numbers: dict[int, list[int]] = {}

    for post in sorted_posts:
        username_raw = post.get("username")
        username_norm = normalize_username(username_raw)
        if not username_norm:
            continue

        username_pid = pseudonymize_username(username_raw, pseudonym_key)
        if not username_pid:
            continue
        user_id = post.get("user_id")
        user_platform_id = str(user_id) if user_id is not None else f"pid:{username_pid}"
        user_pk = ensure_user(
            db_connection,
            platform="magicians",
            user_platform_id=user_platform_id,
            username_raw=username_raw,
            external_profile_url=None,
            persist_usernames=False,
        )
        username_to_user[username_norm] = (user_pk, user_platform_id)

        content_raw = post.get("cooked", "")
        content_clean = clean_cooked_html(content_raw)
        mentioned_users = sorted(extract_mentions(post))
        mentioned_user_pids = sorted(
            {
                mention_pid
                for mention_pid in (
                    pseudonymize_username(mention_name, pseudonym_key)
                    for mention_name in mentioned_users
                )
                if mention_pid
            }
        )
        quote_post_numbers = sorted(extract_quote_post_numbers(post))

        is_edited = (
            1
            if post.get("updated_at")
            and post.get("created_at")
            and post.get("updated_at") != post.get("created_at")
            else 0
        )
        is_deleted = 1 if post.get("deleted_at") else 0

        cursor.execute(
            """
            INSERT INTO posts (
                platform,
                post_id,
                thread_pk,
                user_pk,
                user_platform_id,
                post_number,
                created_at,
                content_raw,
                content_clean,
                reply_to_post_number,
                quoted_post_id,
                like_count,
                mentioned_users_json,
                is_deleted,
                is_edited,
                scrape_run_id,
                raw_id
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "magicians",
                str(post["id"]),
                thread_pk,
                user_pk,
                user_platform_id,
                int(post["post_number"]),
                post.get("created_at"),
                content_raw,
                content_clean,
                post.get("reply_to_post_number"),
                None,
                int(post.get("like_count", 0) or 0),
                json.dumps(mentioned_user_pids),
                is_deleted,
                is_edited,
                scrape_run_id,
                topic_raw_id,
            ),
        )
        post_pk = int(cursor.lastrowid)
        post_number = int(post["post_number"])
        post_number_to_record[post_number] = {
            "post_pk": post_pk,
            "post_id": str(post["id"]),
            "user_pk": user_pk,
            "user_platform_id": user_platform_id,
            "username_norm": username_norm,
            "created_at": post.get("created_at"),
            "mentions": mentioned_users,
        }
        deferred_quote_numbers[post_number] = quote_post_numbers

    interactions_rows: list[tuple[Any, ...]] = []
    latest_post_by_username: dict[str, int] = {}

    for post_number in sorted(post_number_to_record):
        source = post_number_to_record[post_number]

        cursor.execute(
            """
            SELECT reply_to_post_number FROM posts
            WHERE thread_pk = ? AND post_number = ?
            """,
            (thread_pk, post_number),
        )
        reply_row = cursor.fetchone()
        reply_to_post_number = int(reply_row[0]) if reply_row and reply_row[0] is not None else None
        if reply_to_post_number is not None and reply_to_post_number in post_number_to_record:
            target = post_number_to_record[reply_to_post_number]
            if source["user_pk"] != target["user_pk"]:
                interactions_rows.append(
                    (
                        "magicians",
                        thread_pk,
                        source["user_pk"],
                        target["user_pk"],
                        source["post_pk"],
                        target["post_pk"],
                        source["user_platform_id"],
                        target["user_platform_id"],
                        "reply",
                        source["created_at"],
                        1,
                        "discourse_reply_to_post_number",
                    )
                )

        for mention_name in source["mentions"]:
            if mention_name == source["username_norm"]:
                continue
            target_user = username_to_user.get(mention_name)
            if not target_user:
                continue
            target_user_pk, target_user_platform_id = target_user
            target_post_pk = latest_post_by_username.get(mention_name)
            interactions_rows.append(
                (
                    "magicians",
                    thread_pk,
                    source["user_pk"],
                    target_user_pk,
                    source["post_pk"],
                    target_post_pk,
                    source["user_platform_id"],
                    target_user_platform_id,
                    "mention",
                    source["created_at"],
                    1,
                    "discourse_cooked_mention",
                )
            )

        quote_numbers = deferred_quote_numbers.get(post_number, [])
        if quote_numbers:
            first_resolved_quote_post_id: str | None = None
            for quote_post_number in quote_numbers:
                target = post_number_to_record.get(quote_post_number)
                if not target:
                    continue
                if first_resolved_quote_post_id is None:
                    first_resolved_quote_post_id = target["post_id"]
                if source["user_pk"] != target["user_pk"]:
                    interactions_rows.append(
                        (
                            "magicians",
                            thread_pk,
                            source["user_pk"],
                            target["user_pk"],
                            source["post_pk"],
                            target["post_pk"],
                            source["user_platform_id"],
                            target["user_platform_id"],
                            "quote",
                            source["created_at"],
                            1,
                            "discourse_cooked_quote",
                        )
                    )

            if first_resolved_quote_post_id:
                cursor.execute(
                    "UPDATE posts SET quoted_post_id = ? WHERE post_pk = ?",
                    (first_resolved_quote_post_id, source["post_pk"]),
                )

        latest_post_by_username[source["username_norm"]] = source["post_pk"]

    if interactions_rows:
        cursor.executemany(
            """
            INSERT OR IGNORE INTO interactions (
                platform,
                thread_pk,
                source_user_pk,
                target_user_pk,
                source_post_pk,
                target_post_pk,
                source_user_platform_id,
                target_user_platform_id,
                interaction_type,
                timestamp,
                weight,
                extraction_method
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            interactions_rows,
        )

    cursor.execute(
        """
        UPDATE discussion_targets
        SET reachability_status = 'done',
            last_checked_at = DATETIME('now'),
            notes = ?
        WHERE source_type = 'magicians'
            AND (
                discussion_url = ?
                OR discussion_url LIKE ?
                OR discussion_url LIKE ?
            )
        """,
        (
            f"thread_scraped:{thread_id}",
            target_url,
            f"%/{thread_id}",
            f"%/{thread_id}/%",
        ),
    )

    db_connection.commit()
    return {
        "thread_pk": thread_pk,
        "thread_id": thread_id,
        "posts_inserted": len(post_number_to_record),
        "interactions_inserted": len(interactions_rows),
    }


def main() -> None:
    args = parse_args()
    db_path = resolve_db_path(args.db_path)

    try:
        import requests
    except ImportError as exc:
        raise RuntimeError(
            "Missing dependency 'requests'. Install requirements before running this script."
        ) from exc

    if not args.skip_backup:
        backup_path = create_timestamped_backup(db_path, "scrape_one_thread")
        if backup_path:
            print(f"[backup] Created: {backup_path}")

    db_connection = connect_rw(db_path)
    if not args.skip_migration:
        apply_schema_v1(db_connection)

    run_id = start_scrape_run(
        db_connection,
        job_name="scrape_one_thread",
        config_json=json.dumps(vars(args), sort_keys=True),
    )

    records_inserted = 0
    records_failed = 0

    try:
        result = scrape_magicians_thread(
            db_connection,
            target_url=args.target_url,
            proposal_number=args.proposal_number,
            max_retries=args.max_retries,
            timeout_seconds=args.timeout_seconds,
            request_delay=args.request_delay,
            scrape_run_id=run_id,
        )
        records_inserted = result["posts_inserted"] + result["interactions_inserted"]
        finish_scrape_run(
            db_connection,
            scrape_run_id=run_id,
            status="success",
            records_inserted=records_inserted,
            records_failed=records_failed,
        )
        print(
            f"[scrape_one_thread] Done. thread_id={result['thread_id']}, "
            f"posts={result['posts_inserted']}, interactions={result['interactions_inserted']}"
        )
    except Exception:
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
