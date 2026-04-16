from __future__ import annotations

import argparse
import json
import os
import re
import time
from typing import Any, Optional
from urllib.parse import urlparse

from project_utils import (
    connect_rw,
    create_timestamped_backup,
    ensure_user,
    finish_scrape_run,
    normalize_username,
    record_raw_payload,
    resolve_db_path,
    start_scrape_run,
)
from pseudonym_utils import get_pseudonym_key_from_env, pseudonymize_username
from schema import apply_schema_v1


RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
MENTION_RE = re.compile(r"(?<![A-Za-z0-9_`])@([A-Za-z0-9-]{1,39})")
FENCED_CODE_RE = re.compile(r"```[\s\S]*?```")
INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
QUOTE_LINE_RE = re.compile(r"(?m)^\s*>\s?.*$")
MARKDOWN_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
HTML_TAG_RE = re.compile(r"<[^>]+>")
WHITESPACE_RE = re.compile(r"\s+")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Mass scrape GitHub discussion targets into canonical schema tables."
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="Path to SQLite database (default: project root eip_network.db or EIP_DB_PATH env var).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=50,
        help="Maximum number of queued GitHub targets to scrape in this run.",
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
        default=0.2,
        help="Delay between paginated requests in seconds.",
    )
    parser.add_argument(
        "--include-failed",
        action="store_true",
        help="Include previously failed GitHub targets in this run.",
    )
    parser.add_argument(
        "--github-token",
        default=None,
        help="GitHub personal access token. If omitted, uses GITHUB_TOKEN env var.",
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


def clean_github_markdown(text: Optional[str]) -> str:
    if not text:
        return ""
    value = text
    value = FENCED_CODE_RE.sub(" ", value)
    value = QUOTE_LINE_RE.sub(" ", value)
    value = INLINE_CODE_RE.sub(" ", value)
    value = MARKDOWN_LINK_RE.sub(r"\1", value)
    value = HTML_TAG_RE.sub(" ", value)
    value = WHITESPACE_RE.sub(" ", value).strip()
    return value


def extract_github_mentions(text: Optional[str]) -> list[str]:
    if not text:
        return []
    mentions = {normalize_username(match) for match in MENTION_RE.findall(text)}
    return sorted(name for name in mentions if name)


def parse_github_issue_target(target_url: str) -> tuple[str, str, int]:
    parsed = urlparse(target_url.strip())
    if parsed.scheme not in {"http", "https"}:
        raise ValueError(f"Unsupported URL scheme for GitHub target: {target_url}")
    if parsed.netloc.lower() not in {"github.com", "www.github.com"}:
        raise ValueError(f"Unsupported GitHub host: {target_url}")

    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) < 4:
        raise ValueError(f"Unsupported GitHub target URL format: {target_url}")

    owner, repo = parts[0], parts[1]
    section = parts[2].lower()
    number = parts[3]
    if section not in {"issues", "pull"} or not number.isdigit():
        raise ValueError(f"Only issue/pull thread URLs are supported currently: {target_url}")

    return owner, repo, int(number)


def fetch_json_with_retries(
    session: Any,
    *,
    url: str,
    headers: dict[str, str],
    max_retries: int,
    timeout_seconds: float,
) -> tuple[int, Any]:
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
            elif (
                response.status_code == 403
                and response.headers.get("X-RateLimit-Remaining") == "0"
            ):
                reset_raw = response.headers.get("X-RateLimit-Reset")
                if reset_raw and reset_raw.isdigit():
                    wait_seconds = max(1, int(reset_raw) - int(time.time()) + 1)
                else:
                    wait_seconds = min(60, 2 ** (attempt - 1))
                if attempt < max_retries:
                    time.sleep(min(wait_seconds, 300))
                    continue
                last_error = f"GitHub rate limit exceeded for {url}"
            else:
                raise RuntimeError(f"Non-retryable HTTP status {response.status_code} for {url}")

        if attempt < max_retries:
            sleep_seconds = min(30, 2 ** (attempt - 1))
            time.sleep(sleep_seconds)

    raise RuntimeError(f"Failed after {max_retries} attempts: {last_error}")


def fetch_issue_comments(
    session: Any,
    *,
    owner: str,
    repo: str,
    issue_number: int,
    headers: dict[str, str],
    max_retries: int,
    timeout_seconds: float,
    request_delay: float,
    db_connection,
    scrape_run_id: int,
) -> list[dict[str, Any]]:
    comments: list[dict[str, Any]] = []
    page = 1
    while True:
        comments_url = (
            f"https://api.github.com/repos/{owner}/{repo}/issues/{issue_number}/comments"
            f"?per_page=100&page={page}"
        )
        status_code, payload = fetch_json_with_retries(
            session,
            url=comments_url,
            headers=headers,
            max_retries=max_retries,
            timeout_seconds=timeout_seconds,
        )
        record_raw_payload(
            db_connection,
            source_type="github_issue_comments_page",
            source_url=comments_url,
            http_status=status_code,
            payload=payload,
            scrape_run_id=scrape_run_id,
        )

        if not isinstance(payload, list):
            raise RuntimeError(f"Unexpected comments payload type for {comments_url}")

        comments.extend(payload)
        if len(payload) < 100:
            break

        page += 1
        if request_delay > 0:
            time.sleep(request_delay)

    return comments


def upsert_thread(
    db_connection,
    *,
    owner: str,
    repo: str,
    issue_number: int,
    proposal_number: int,
    target_url: str,
    issue_payload: dict[str, Any],
    scrape_run_id: int,
    raw_id: int,
) -> int:
    cursor = db_connection.cursor()
    thread_id = f"issue:{owner.lower()}/{repo.lower()}#{issue_number}"
    category = "pull" if "pull_request" in issue_payload else "issue"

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
        VALUES ('github', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
            thread_id,
            proposal_number,
            issue_payload.get("title"),
            issue_payload.get("created_at"),
            category,
            issue_payload.get("comments"),
            issue_payload.get("comments"),
            issue_payload.get("html_url") or target_url,
            scrape_run_id,
            raw_id,
        ),
    )
    cursor.execute(
        "SELECT thread_pk FROM threads WHERE platform = 'github' AND thread_id = ?",
        (thread_id,),
    )
    row = cursor.fetchone()
    if not row:
        raise RuntimeError("Unable to upsert/select GitHub thread.")
    return int(row[0])


def normalize_github_user_payload(user_payload: Optional[dict[str, Any]]) -> tuple[Optional[str], Optional[str], Optional[str]]:
    if not isinstance(user_payload, dict):
        return None, None, None

    login = user_payload.get("login")
    normalized_login = normalize_username(login)
    user_id = user_payload.get("id")
    user_platform_id: Optional[str]
    if user_id is not None:
        user_platform_id = str(user_id)
    else:
        user_platform_id = f"login:{normalized_login}" if normalized_login else None
    profile_url = user_payload.get("html_url")
    return user_platform_id, login, profile_url


def scrape_github_target(
    db_connection,
    *,
    target_url: str,
    proposal_number: int,
    target_id: int,
    max_retries: int,
    timeout_seconds: float,
    request_delay: float,
    scrape_run_id: int,
    github_token: Optional[str],
) -> dict[str, int]:
    import requests

    owner, repo, issue_number = parse_github_issue_target(target_url)

    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "EIP-Governance-Research-Bot/1.0",
    }
    if github_token:
        headers["Authorization"] = f"Bearer {github_token}"

    session = requests.Session()
    pseudonym_key = get_pseudonym_key_from_env("PSEUDONYM_KEY")
    issue_url = f"https://api.github.com/repos/{owner}/{repo}/issues/{issue_number}"
    status_code, issue_payload = fetch_json_with_retries(
        session,
        url=issue_url,
        headers=headers,
        max_retries=max_retries,
        timeout_seconds=timeout_seconds,
    )
    issue_raw_id = record_raw_payload(
        db_connection,
        source_type="github_issue",
        source_url=issue_url,
        http_status=status_code,
        payload=issue_payload,
        scrape_run_id=scrape_run_id,
    )

    comments = fetch_issue_comments(
        session,
        owner=owner,
        repo=repo,
        issue_number=issue_number,
        headers=headers,
        max_retries=max_retries,
        timeout_seconds=timeout_seconds,
        request_delay=request_delay,
        db_connection=db_connection,
        scrape_run_id=scrape_run_id,
    )

    thread_pk = upsert_thread(
        db_connection,
        owner=owner,
        repo=repo,
        issue_number=issue_number,
        proposal_number=proposal_number,
        target_url=target_url,
        issue_payload=issue_payload,
        scrape_run_id=scrape_run_id,
        raw_id=issue_raw_id,
    )

    cursor = db_connection.cursor()
    cursor.execute("DELETE FROM interactions WHERE thread_pk = ?", (thread_pk,))
    cursor.execute("DELETE FROM reactions WHERE post_pk IN (SELECT post_pk FROM posts WHERE thread_pk = ?)", (thread_pk,))
    cursor.execute("DELETE FROM posts WHERE thread_pk = ?", (thread_pk,))
    db_connection.commit()

    post_entries: list[dict[str, Any]] = []
    post_entries.append(
        {
            "platform_post_id": f"issue:{issue_payload.get('id')}",
            "created_at": issue_payload.get("created_at"),
            "updated_at": issue_payload.get("updated_at"),
            "body": issue_payload.get("body") or "",
            "user": issue_payload.get("user"),
            "in_reply_to_comment_id": None,
            "raw_id": issue_raw_id,
        }
    )

    comments_sorted = sorted(
        comments,
        key=lambda item: (
            item.get("created_at") or "",
            int(item.get("id") or 0),
        ),
    )
    for comment in comments_sorted:
        post_entries.append(
            {
                "platform_post_id": f"issue_comment:{comment.get('id')}",
                "created_at": comment.get("created_at"),
                "updated_at": comment.get("updated_at"),
                "body": comment.get("body") or "",
                "user": comment.get("user"),
                "in_reply_to_comment_id": comment.get("in_reply_to_id"),
                "raw_id": issue_raw_id,
            }
        )

    comment_id_to_post_number: dict[int, int] = {}
    for index, entry in enumerate(post_entries, start=1):
        entry["post_number"] = index
        entry_id = entry.get("platform_post_id", "")
        if isinstance(entry_id, str) and entry_id.startswith("issue_comment:"):
            maybe_id = entry_id.split(":", 1)[1]
            if maybe_id.isdigit():
                comment_id_to_post_number[int(maybe_id)] = index

    post_number_to_record: dict[int, dict[str, Any]] = {}
    username_to_user: dict[str, tuple[int, str]] = {}

    for entry in post_entries:
        user_platform_id, username_raw, profile_url = normalize_github_user_payload(entry.get("user"))
        user_pk: Optional[int] = None
        username_norm = normalize_username(username_raw)
        username_pid = pseudonymize_username(username_raw, pseudonym_key)

        if user_platform_id is None and username_pid:
            user_platform_id = f"pid:{username_pid}"
        elif user_platform_id is not None and str(user_platform_id).startswith("login:") and username_pid:
            user_platform_id = f"pid:{username_pid}"

        if user_platform_id:
            user_pk = ensure_user(
                db_connection,
                platform="github",
                user_platform_id=user_platform_id,
                username_raw=username_raw,
                external_profile_url=None,
                persist_usernames=False,
            )
            if username_norm:
                username_to_user[username_norm] = (user_pk, user_platform_id)

        reply_to_post_number: Optional[int] = None
        in_reply_to_comment_id = entry.get("in_reply_to_comment_id")
        if isinstance(in_reply_to_comment_id, int):
            reply_to_post_number = comment_id_to_post_number.get(in_reply_to_comment_id)

        body_raw = str(entry.get("body") or "")
        mentions = extract_github_mentions(body_raw)
        mention_pids = sorted(
            {
                mention_pid
                for mention_pid in (
                    pseudonymize_username(mention_name, pseudonym_key)
                    for mention_name in mentions
                )
                if mention_pid
            }
        )
        is_edited = (
            1
            if entry.get("updated_at")
            and entry.get("created_at")
            and entry.get("updated_at") != entry.get("created_at")
            else 0
        )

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
                "github",
                str(entry["platform_post_id"]),
                thread_pk,
                user_pk,
                user_platform_id,
                int(entry["post_number"]),
                entry.get("created_at"),
                body_raw,
                clean_github_markdown(body_raw),
                reply_to_post_number,
                None,
                0,
                json.dumps(mention_pids),
                0,
                is_edited,
                scrape_run_id,
                entry.get("raw_id"),
            ),
        )
        post_pk = int(cursor.lastrowid)
        post_number = int(entry["post_number"])
        post_number_to_record[post_number] = {
            "post_pk": post_pk,
            "post_id": str(entry["platform_post_id"]),
            "user_pk": user_pk,
            "user_platform_id": user_platform_id,
            "username_norm": username_norm,
            "created_at": entry.get("created_at"),
            "mentions": mentions,
            "reply_to_post_number": reply_to_post_number,
        }

    interactions_rows: list[tuple[Any, ...]] = []
    latest_post_by_username: dict[str, int] = {}
    for post_number in sorted(post_number_to_record):
        source = post_number_to_record[post_number]
        if not source["user_pk"] or not source["user_platform_id"]:
            continue

        reply_to_post_number = source["reply_to_post_number"]
        if reply_to_post_number is not None and reply_to_post_number in post_number_to_record:
            target = post_number_to_record[reply_to_post_number]
            if target["user_pk"] and source["user_pk"] != target["user_pk"]:
                interactions_rows.append(
                    (
                        "github",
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
                        "github_in_reply_to_comment",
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
                    "github",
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
                    "github_markdown_mention",
                )
            )

        if source["username_norm"]:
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
        WHERE target_id = ?
        """,
        (f"thread_scraped:issue:{owner}/{repo}#{issue_number}", target_id),
    )

    db_connection.commit()
    return {
        "thread_pk": thread_pk,
        "thread_id": issue_number,
        "posts_inserted": len(post_entries),
        "interactions_inserted": len(interactions_rows),
    }


def main() -> None:
    args = parse_args()
    db_path = resolve_db_path(args.db_path)

    if not args.skip_backup:
        backup_path = create_timestamped_backup(db_path, "mass_scrape_github")
        if backup_path:
            print(f"[backup] Created: {backup_path}")

    db_connection = connect_rw(db_path)
    if not args.skip_migration:
        apply_schema_v1(db_connection)

    token_from_env = os.getenv("GITHUB_TOKEN")
    github_token = args.github_token or token_from_env
    safe_config = vars(args).copy()
    safe_config["github_token"] = "***provided***" if args.github_token else None
    safe_config["github_token_from_env"] = bool(token_from_env and not args.github_token)

    run_id = start_scrape_run(
        db_connection,
        job_name="mass_scrape_github",
        config_json=json.dumps(safe_config, sort_keys=True),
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
                WHERE source_type = 'github'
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
                WHERE source_type = 'github'
                    AND reachability_status = 'pending'
                ORDER BY proposal_number ASC
                LIMIT ?
                """,
                (args.limit,),
            )
        targets = cursor.fetchall()
        print(f"[mass_scrape_github] Targets selected: {len(targets)}")

        for target_id, proposal_number, discussion_url in targets:
            try:
                result = scrape_github_target(
                    db_connection,
                    target_url=discussion_url,
                    proposal_number=int(proposal_number),
                    target_id=int(target_id),
                    max_retries=args.max_retries,
                    timeout_seconds=args.timeout_seconds,
                    request_delay=args.request_delay,
                    scrape_run_id=run_id,
                    github_token=github_token,
                )
                scraped_threads += 1
                inserted_total += result["posts_inserted"] + result["interactions_inserted"]
                print(
                    f"[mass_scrape_github] proposal={proposal_number} thread={result['thread_id']} "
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
                    (f"error:{exc}", int(target_id)),
                )
                db_connection.commit()
                print(f"[mass_scrape_github] Failed proposal={proposal_number} url={discussion_url}: {exc}")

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
        f"[mass_scrape_github] Complete. scraped_threads={scraped_threads}, "
        f"inserted_records={inserted_total}, failed_targets={failed_total}"
    )


if __name__ == "__main__":
    main()
