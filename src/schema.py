from __future__ import annotations

import sqlite3


SCHEMA_VERSION = "v1_core_research_pipeline"


def table_exists(db_connection: sqlite3.Connection, table_name: str) -> bool:
    cursor = db_connection.cursor()
    cursor.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    )
    return cursor.fetchone() is not None


def table_has_rows(db_connection: sqlite3.Connection, table_name: str) -> bool:
    cursor = db_connection.cursor()
    cursor.execute(f"SELECT 1 FROM {table_name} LIMIT 1")
    return cursor.fetchone() is not None


def has_migration(db_connection: sqlite3.Connection, version: str) -> bool:
    if not table_exists(db_connection, "schema_migrations"):
        return False
    cursor = db_connection.cursor()
    cursor.execute(
        "SELECT 1 FROM schema_migrations WHERE version = ?",
        (version,),
    )
    return cursor.fetchone() is not None


def column_names(db_connection: sqlite3.Connection, table_name: str) -> set[str]:
    cursor = db_connection.cursor()
    cursor.execute(f"PRAGMA table_info({table_name})")
    return {row[1] for row in cursor.fetchall()}


def ensure_users_username_pid_column(db_connection: sqlite3.Connection) -> bool:
    if not table_exists(db_connection, "users"):
        return False
    if "username_pid" in column_names(db_connection, "users"):
        return False
    db_connection.execute("ALTER TABLE users ADD COLUMN username_pid TEXT")
    return True


def ensure_users_username_pid_index(db_connection: sqlite3.Connection) -> None:
    if not table_exists(db_connection, "users"):
        return
    db_connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_users_platform_pid ON users(platform, username_pid)"
    )


def sql_col(table_name: str, table_cols: set[str], preferred_name: str, fallback_sql: str) -> str:
    if preferred_name in table_cols:
        return f"{table_name}.{preferred_name}"
    return fallback_sql


def rename_legacy_table(db_connection: sqlite3.Connection, table_name: str) -> None:
    legacy_name = f"{table_name}_pre_v1"
    if table_exists(db_connection, table_name) and not table_exists(db_connection, legacy_name):
        db_connection.execute(f"ALTER TABLE {table_name} RENAME TO {legacy_name}")


def create_schema_v1(db_connection: sqlite3.Connection) -> None:
    db_connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version TEXT PRIMARY KEY,
            applied_at TEXT NOT NULL,
            notes TEXT
        );

        CREATE TABLE IF NOT EXISTS scrape_runs (
            scrape_run_id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_name TEXT NOT NULL,
            started_at TEXT NOT NULL,
            ended_at TEXT,
            git_commit_or_version TEXT,
            config_json TEXT,
            status TEXT NOT NULL,
            records_inserted INTEGER NOT NULL DEFAULT 0,
            records_failed INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS raw_payloads (
            raw_id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_type TEXT NOT NULL,
            source_url TEXT NOT NULL,
            fetched_at TEXT NOT NULL,
            http_status INTEGER,
            payload_hash TEXT,
            payload_path TEXT,
            scrape_run_id INTEGER,
            FOREIGN KEY(scrape_run_id) REFERENCES scrape_runs(scrape_run_id)
        );

        CREATE TABLE IF NOT EXISTS proposals (
            proposal_number INTEGER PRIMARY KEY,
            repo_source TEXT,
            title TEXT,
            status TEXT,
            type TEXT,
            category TEXT,
            created_date TEXT,
            discussion_url TEXT,
            status_label_binary TEXT,
            status_snapshot_date TEXT
        );

        CREATE TABLE IF NOT EXISTS authors (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE
        );

        CREATE TABLE IF NOT EXISTS proposal_authors (
            proposal_author_id INTEGER PRIMARY KEY AUTOINCREMENT,
            proposal_number INTEGER NOT NULL,
            author_name_raw TEXT NOT NULL,
            author_name_norm TEXT NOT NULL,
            source_file TEXT,
            parse_confidence REAL NOT NULL DEFAULT 1.0,
            FOREIGN KEY(proposal_number) REFERENCES proposals(proposal_number),
            UNIQUE (proposal_number, author_name_raw)
        );

        CREATE TABLE IF NOT EXISTS proposal_dependencies (
            proposal_number INTEGER NOT NULL,
            depends_on_proposal INTEGER NOT NULL,
            dependency_type TEXT NOT NULL DEFAULT 'requires',
            FOREIGN KEY(proposal_number) REFERENCES proposals(proposal_number),
            PRIMARY KEY (proposal_number, depends_on_proposal, dependency_type)
        );

        CREATE TABLE IF NOT EXISTS discussion_targets (
            target_id INTEGER PRIMARY KEY AUTOINCREMENT,
            proposal_number INTEGER NOT NULL,
            source_type TEXT NOT NULL,
            discussion_url TEXT NOT NULL,
            linkage_method TEXT,
            linkage_confidence REAL,
            reachability_status TEXT NOT NULL DEFAULT 'pending',
            last_checked_at TEXT,
            notes TEXT,
            FOREIGN KEY(proposal_number) REFERENCES proposals(proposal_number),
            UNIQUE (proposal_number, discussion_url)
        );

        CREATE TABLE IF NOT EXISTS threads (
            thread_pk INTEGER PRIMARY KEY AUTOINCREMENT,
            platform TEXT NOT NULL,
            thread_id TEXT NOT NULL,
            proposal_number INTEGER,
            title TEXT,
            created_at TEXT,
            category TEXT,
            views INTEGER,
            reply_count INTEGER,
            url TEXT,
            scrape_run_id INTEGER,
            raw_id INTEGER,
            FOREIGN KEY(proposal_number) REFERENCES proposals(proposal_number),
            FOREIGN KEY(scrape_run_id) REFERENCES scrape_runs(scrape_run_id),
            FOREIGN KEY(raw_id) REFERENCES raw_payloads(raw_id),
            UNIQUE (platform, thread_id)
        );

        CREATE TABLE IF NOT EXISTS users (
            user_pk INTEGER PRIMARY KEY AUTOINCREMENT,
            platform TEXT NOT NULL,
            user_platform_id TEXT NOT NULL,
            username_raw TEXT,
            username_norm TEXT,
            username_pid TEXT,
            external_profile_url TEXT,
            join_date TEXT,
            UNIQUE (platform, user_platform_id)
        );

        CREATE TABLE IF NOT EXISTS posts (
            post_pk INTEGER PRIMARY KEY AUTOINCREMENT,
            platform TEXT NOT NULL,
            post_id TEXT NOT NULL,
            thread_pk INTEGER NOT NULL,
            user_pk INTEGER,
            user_platform_id TEXT,
            post_number INTEGER,
            created_at TEXT,
            content_raw TEXT,
            content_clean TEXT,
            reply_to_post_number INTEGER,
            quoted_post_id TEXT,
            like_count INTEGER NOT NULL DEFAULT 0,
            mentioned_users_json TEXT,
            is_deleted INTEGER NOT NULL DEFAULT 0,
            is_edited INTEGER NOT NULL DEFAULT 0,
            scrape_run_id INTEGER,
            raw_id INTEGER,
            FOREIGN KEY(thread_pk) REFERENCES threads(thread_pk),
            FOREIGN KEY(user_pk) REFERENCES users(user_pk),
            FOREIGN KEY(scrape_run_id) REFERENCES scrape_runs(scrape_run_id),
            FOREIGN KEY(raw_id) REFERENCES raw_payloads(raw_id),
            UNIQUE (platform, post_id),
            UNIQUE (thread_pk, post_number)
        );

        CREATE TABLE IF NOT EXISTS interactions (
            interaction_id INTEGER PRIMARY KEY AUTOINCREMENT,
            platform TEXT NOT NULL,
            thread_pk INTEGER NOT NULL,
            source_user_pk INTEGER NOT NULL,
            target_user_pk INTEGER NOT NULL,
            source_post_pk INTEGER NOT NULL,
            target_post_pk INTEGER,
            source_user_platform_id TEXT,
            target_user_platform_id TEXT,
            interaction_type TEXT NOT NULL,
            timestamp TEXT,
            weight INTEGER NOT NULL DEFAULT 1,
            extraction_method TEXT NOT NULL DEFAULT 'direct',
            FOREIGN KEY(thread_pk) REFERENCES threads(thread_pk),
            FOREIGN KEY(source_user_pk) REFERENCES users(user_pk),
            FOREIGN KEY(target_user_pk) REFERENCES users(user_pk),
            FOREIGN KEY(source_post_pk) REFERENCES posts(post_pk),
            FOREIGN KEY(target_post_pk) REFERENCES posts(post_pk),
            UNIQUE (source_post_pk, target_post_pk, interaction_type, extraction_method)
        );

        CREATE TABLE IF NOT EXISTS reactions (
            reaction_id INTEGER PRIMARY KEY AUTOINCREMENT,
            platform TEXT NOT NULL,
            post_pk INTEGER NOT NULL,
            user_pk INTEGER NOT NULL,
            reaction_type TEXT NOT NULL DEFAULT 'like',
            timestamp TEXT,
            FOREIGN KEY(post_pk) REFERENCES posts(post_pk),
            FOREIGN KEY(user_pk) REFERENCES users(user_pk),
            UNIQUE (platform, post_pk, user_pk, reaction_type)
        );

        CREATE TABLE IF NOT EXISTS identities (
            identity_id INTEGER PRIMARY KEY AUTOINCREMENT,
            canonical_name TEXT NOT NULL UNIQUE,
            identity_status TEXT NOT NULL DEFAULT 'active'
        );

        CREATE TABLE IF NOT EXISTS identity_links (
            identity_link_id INTEGER PRIMARY KEY AUTOINCREMENT,
            identity_id INTEGER NOT NULL,
            user_platform_id_or_author_key TEXT NOT NULL,
            confidence_score REAL NOT NULL,
            method TEXT NOT NULL,
            evidence_json TEXT,
            review_state TEXT NOT NULL DEFAULT 'pending',
            reviewer TEXT,
            reviewed_at TEXT,
            FOREIGN KEY(identity_id) REFERENCES identities(identity_id),
            UNIQUE (identity_id, user_platform_id_or_author_key)
        );

        CREATE TABLE IF NOT EXISTS sentiment_scores (
            sentiment_id INTEGER PRIMARY KEY AUTOINCREMENT,
            post_pk INTEGER NOT NULL,
            model_name TEXT NOT NULL,
            model_version TEXT,
            sentiment_score REAL,
            sentiment_label TEXT,
            confidence REAL,
            inference_timestamp TEXT NOT NULL,
            FOREIGN KEY(post_pk) REFERENCES posts(post_pk),
            UNIQUE (post_pk, model_name, model_version)
        );

        CREATE INDEX IF NOT EXISTS idx_threads_proposal ON threads(proposal_number);
        CREATE INDEX IF NOT EXISTS idx_threads_platform_id ON threads(platform, thread_id);
        CREATE INDEX IF NOT EXISTS idx_users_platform_norm ON users(platform, username_norm);
        CREATE INDEX IF NOT EXISTS idx_users_platform_pid ON users(platform, username_pid);
        CREATE INDEX IF NOT EXISTS idx_posts_thread_created ON posts(thread_pk, created_at);
        CREATE INDEX IF NOT EXISTS idx_posts_user ON posts(user_pk);
        CREATE INDEX IF NOT EXISTS idx_interactions_thread_type ON interactions(thread_pk, interaction_type);
        CREATE INDEX IF NOT EXISTS idx_interactions_src_target ON interactions(source_user_pk, target_user_pk);
        CREATE INDEX IF NOT EXISTS idx_targets_source_status ON discussion_targets(source_type, reachability_status);
        """
    )


def migrate_proposals(db_connection: sqlite3.Connection) -> None:
    if not table_exists(db_connection, "proposals_pre_v1"):
        return

    legacy_cols = column_names(db_connection, "proposals_pre_v1")
    discussion_expr = sql_col("p", legacy_cols, "discussion_url", "p.discussions_to")
    db_connection.execute(
        f"""
        INSERT OR REPLACE INTO proposals (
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
        SELECT
            p.proposal_number,
            p.repo_source,
            p.title,
            p.status,
            p.type,
            p.category,
            p.created_date,
            {discussion_expr},
            CASE
                WHEN LOWER(p.status) IN ('final', 'living') THEN 'accepted'
                WHEN LOWER(p.status) IN ('withdrawn', 'stagnant') THEN 'rejected'
                ELSE NULL
            END,
            DATETIME('now')
        FROM proposals_pre_v1 p
        """
    )


def migrate_proposal_authors(db_connection: sqlite3.Connection) -> None:
    if not table_exists(db_connection, "proposal_authors_pre_v1"):
        return

    legacy_cols = column_names(db_connection, "proposal_authors_pre_v1")

    if "author_name_raw" in legacy_cols:
        db_connection.execute(
            """
            INSERT OR IGNORE INTO proposal_authors (
                proposal_number,
                author_name_raw,
                author_name_norm,
                source_file,
                parse_confidence
            )
            SELECT
                pa.proposal_number,
                pa.author_name_raw,
                COALESCE(pa.author_name_norm, LOWER(TRIM(pa.author_name_raw))),
                COALESCE(pa.source_file, 'legacy'),
                COALESCE(pa.parse_confidence, 1.0)
            FROM proposal_authors_pre_v1 pa
            """
        )
        return

    if "author_id" in legacy_cols and table_exists(db_connection, "authors_pre_v1"):
        db_connection.execute(
            """
            INSERT OR IGNORE INTO proposal_authors (
                proposal_number,
                author_name_raw,
                author_name_norm,
                source_file,
                parse_confidence
            )
            SELECT
                pa.proposal_number,
                a.name,
                LOWER(TRIM(a.name)),
                'legacy',
                1.0
            FROM proposal_authors_pre_v1 pa
            JOIN authors_pre_v1 a
                ON a.id = pa.author_id
            """
        )


def migrate_proposal_dependencies(db_connection: sqlite3.Connection) -> None:
    if not table_exists(db_connection, "proposal_dependencies_pre_v1"):
        return

    legacy_cols = column_names(db_connection, "proposal_dependencies_pre_v1")
    depends_expr = sql_col(
        "pd",
        legacy_cols,
        "depends_on_proposal",
        "pd.requires_proposal_number",
    )
    dependency_type_expr = sql_col(
        "pd",
        legacy_cols,
        "dependency_type",
        "'requires'",
    )
    db_connection.execute(
        f"""
        INSERT OR IGNORE INTO proposal_dependencies (
            proposal_number,
            depends_on_proposal,
            dependency_type
        )
        SELECT
            pd.proposal_number,
            {depends_expr},
            {dependency_type_expr}
        FROM proposal_dependencies_pre_v1 pd
        WHERE {depends_expr} IS NOT NULL
        """
    )


def migrate_threads(db_connection: sqlite3.Connection) -> None:
    if not table_exists(db_connection, "threads_pre_v1"):
        return

    legacy_cols = column_names(db_connection, "threads_pre_v1")
    category_expr = sql_col("t", legacy_cols, "category", "NULL")
    views_expr = sql_col("t", legacy_cols, "views", "NULL")
    reply_count_expr = sql_col("t", legacy_cols, "reply_count", "NULL")
    url_expr = sql_col("t", legacy_cols, "url", "NULL")
    platform_expr = sql_col("t", legacy_cols, "platform", "'magicians'")

    db_connection.execute(
        f"""
        INSERT OR IGNORE INTO threads (
            platform,
            thread_id,
            proposal_number,
            title,
            created_at,
            category,
            views,
            reply_count,
            url
        )
        SELECT
            COALESCE({platform_expr}, 'magicians'),
            CAST(t.thread_id AS TEXT),
            t.proposal_number,
            t.title,
            t.created_at,
            {category_expr},
            {views_expr},
            {reply_count_expr},
            {url_expr}
        FROM threads_pre_v1 t
        """
    )


def migrate_users_from_legacy_posts(db_connection: sqlite3.Connection) -> None:
    if not table_exists(db_connection, "posts_pre_v1"):
        return

    legacy_cols = column_names(db_connection, "posts_pre_v1")
    if "author_username" not in legacy_cols:
        return

    db_connection.execute(
        """
        INSERT OR IGNORE INTO users (
            platform,
            user_platform_id,
            username_raw,
            username_norm
        )
        SELECT
            'magicians',
            LOWER(TRIM(p.author_username)),
            p.author_username,
            LOWER(TRIM(p.author_username))
        FROM posts_pre_v1 p
        WHERE p.author_username IS NOT NULL
            AND TRIM(p.author_username) != ''
        """
    )


def migrate_posts(db_connection: sqlite3.Connection) -> None:
    if not table_exists(db_connection, "posts_pre_v1"):
        return

    legacy_cols = column_names(db_connection, "posts_pre_v1")
    raw_expr = sql_col("p", legacy_cols, "content_raw", "p.content")
    clean_expr = sql_col("p", legacy_cols, "content_clean", raw_expr)
    reply_expr = sql_col("p", legacy_cols, "reply_to_post_number", "NULL")
    platform_expr = sql_col("p", legacy_cols, "platform", "'magicians'")

    db_connection.execute(
        f"""
        INSERT OR IGNORE INTO posts (
            platform,
            post_id,
            thread_pk,
            user_pk,
            user_platform_id,
            post_number,
            created_at,
            content_raw,
            content_clean,
            reply_to_post_number
        )
        SELECT
            COALESCE({platform_expr}, 'magicians'),
            CAST(p.post_id AS TEXT),
            t.thread_pk,
            u.user_pk,
            LOWER(TRIM(p.author_username)),
            p.post_number,
            p.created_at,
            {raw_expr},
            {clean_expr},
            {reply_expr}
        FROM posts_pre_v1 p
        JOIN threads t
            ON t.platform = 'magicians'
            AND t.thread_id = CAST(p.thread_id AS TEXT)
        LEFT JOIN users u
            ON u.platform = 'magicians'
            AND u.user_platform_id = LOWER(TRIM(p.author_username))
        """
    )


def migrate_interactions(db_connection: sqlite3.Connection) -> None:
    if not table_exists(db_connection, "interactions_pre_v1"):
        return

    legacy_cols = column_names(db_connection, "interactions_pre_v1")
    if "source_username" not in legacy_cols or "target_username" not in legacy_cols:
        return
    if "source_post_id" not in legacy_cols:
        return

    target_post_expr = sql_col("i", legacy_cols, "target_post_id", "NULL")
    type_expr = sql_col("i", legacy_cols, "interaction_type", "'reply'")
    weight_expr = sql_col("i", legacy_cols, "weight", "1")
    platform_expr = sql_col("i", legacy_cols, "platform", "'magicians'")
    timestamp_expr = sql_col("i", legacy_cols, "timestamp", "NULL")
    extraction_expr = sql_col("i", legacy_cols, "extraction_method", "'legacy_migration'")

    db_connection.execute(
        f"""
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
        SELECT
            COALESCE({platform_expr}, 'magicians'),
            t.thread_pk,
            su.user_pk,
            tu.user_pk,
            sp.post_pk,
            tp.post_pk,
            LOWER(TRIM(i.source_username)),
            LOWER(TRIM(i.target_username)),
            COALESCE({type_expr}, 'reply'),
            {timestamp_expr},
            COALESCE({weight_expr}, 1),
            COALESCE({extraction_expr}, 'legacy_migration')
        FROM interactions_pre_v1 i
        JOIN threads t
            ON t.platform = 'magicians'
            AND t.thread_id = CAST(i.thread_id AS TEXT)
        JOIN users su
            ON su.platform = 'magicians'
            AND su.user_platform_id = LOWER(TRIM(i.source_username))
        JOIN users tu
            ON tu.platform = 'magicians'
            AND tu.user_platform_id = LOWER(TRIM(i.target_username))
        JOIN posts sp
            ON sp.platform = 'magicians'
            AND sp.post_id = CAST(i.source_post_id AS TEXT)
        LEFT JOIN posts tp
            ON tp.platform = 'magicians'
            AND tp.post_id = CAST({target_post_expr} AS TEXT)
        """
    )


def populate_discussion_targets(db_connection: sqlite3.Connection) -> None:
    db_connection.execute(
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
        SELECT
            proposal_number,
            CASE
                WHEN LOWER(discussion_url) LIKE '%ethereum-magicians.org%' THEN 'magicians'
                WHEN LOWER(discussion_url) LIKE '%github.com%' THEN 'github'
                ELSE 'other'
            END,
            discussion_url,
            'proposal_frontmatter',
            1.0,
            'pending',
            DATETIME('now')
        FROM proposals
        WHERE discussion_url IS NOT NULL
            AND TRIM(discussion_url) != ''
        """
    )


def create_analysis_views(db_connection: sqlite3.Connection) -> None:
    db_connection.executescript(
        """
        CREATE VIEW IF NOT EXISTS proposal_outcome_dataset AS
        SELECT
            proposal_number,
            title,
            status,
            status_label_binary,
            type,
            category,
            created_date
        FROM proposals
        WHERE status_label_binary IS NOT NULL;

        CREATE VIEW IF NOT EXISTS thread_features AS
        SELECT
            t.thread_pk,
            t.platform,
            t.thread_id,
            t.proposal_number,
            COUNT(DISTINCT p.post_pk) AS post_count,
            COUNT(DISTINCT p.user_pk) AS active_user_count,
            COUNT(DISTINCT i.interaction_id) AS interaction_count
        FROM threads t
        LEFT JOIN posts p
            ON p.thread_pk = t.thread_pk
        LEFT JOIN interactions i
            ON i.thread_pk = t.thread_pk
        GROUP BY t.thread_pk, t.platform, t.thread_id, t.proposal_number;
        """
    )


def record_migration(db_connection: sqlite3.Connection, version: str, notes: str) -> None:
    db_connection.execute(
        """
        INSERT OR REPLACE INTO schema_migrations (version, applied_at, notes)
        VALUES (?, DATETIME('now'), ?)
        """,
        (version, notes),
    )


def apply_schema_v1(
    db_connection: sqlite3.Connection,
    *,
    force: bool = False,
) -> bool:
    already_applied = has_migration(db_connection, SCHEMA_VERSION)
    if already_applied and not force:
        changed = ensure_users_username_pid_column(db_connection)
        ensure_users_username_pid_index(db_connection)
        if changed:
            db_connection.commit()
        return False

    legacy_tables = [
        "proposals",
        "authors",
        "proposal_authors",
        "proposal_dependencies",
        "threads",
        "posts",
        "interactions",
    ]

    for table_name in legacy_tables:
        rename_legacy_table(db_connection, table_name)

    create_schema_v1(db_connection)
    migrate_proposals(db_connection)
    migrate_proposal_authors(db_connection)
    migrate_proposal_dependencies(db_connection)
    migrate_threads(db_connection)
    migrate_users_from_legacy_posts(db_connection)
    migrate_posts(db_connection)
    migrate_interactions(db_connection)
    populate_discussion_targets(db_connection)
    create_analysis_views(db_connection)
    ensure_users_username_pid_column(db_connection)
    ensure_users_username_pid_index(db_connection)
    record_migration(
        db_connection,
        version=SCHEMA_VERSION,
        notes="Canonical research schema with provenance, identity, and multiplex interactions.",
    )
    db_connection.commit()
    return True


def reset_social_layer(db_connection: sqlite3.Connection) -> None:
    db_connection.execute("DELETE FROM reactions")
    db_connection.execute("DELETE FROM interactions")
    db_connection.execute("DELETE FROM sentiment_scores")
    db_connection.execute("DELETE FROM posts")
    db_connection.execute("DELETE FROM users WHERE platform IN ('magicians', 'github')")
    db_connection.execute("DELETE FROM threads WHERE platform IN ('magicians', 'github')")
    db_connection.commit()
