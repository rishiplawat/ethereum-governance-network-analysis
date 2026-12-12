from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from identity_resolution_utils import (
    make_author_pid_key,
    normalize_pid,
    parse_user_pid_key,
)
from project_utils import PROJECT_ROOT, actor_label_from_pid, connect_ro, resolve_db_path, utc_now_iso


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Analyze proposal influence through Nakamoto cohort authorship/sponsorship."
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="Path to SQLite database (default: project root eip_network.db or EIP_DB_PATH env var).",
    )
    parser.add_argument(
        "--output-dir",
        default="analysis_outputs/nakamoto_cohort_influence",
        help="Output directory for Nakamoto cohort analysis artifacts.",
    )
    parser.add_argument(
        "--cohort-threshold",
        type=float,
        default=0.51,
        help="Cumulative post-share threshold to define Nakamoto cohort.",
    )
    parser.add_argument(
        "--sponsor-threshold",
        type=float,
        default=0.50,
        help="Elite post-share threshold for 'elite-sponsored' classification.",
    )
    parser.add_argument(
        "--min-elite-posts",
        type=int,
        default=3,
        help="Minimum elite posts required for 'elite-sponsored' classification.",
    )
    parser.add_argument(
        "--mapping-source",
        choices=["exact_pid", "identity_links"],
        default="exact_pid",
        help=(
            "Author-to-user mapping source. 'exact_pid' matches proposal-author PIDs "
            "directly to users.username_pid. 'identity_links' only accepts approved "
            "author_pid/user_pid links where both sides resolve to the same PID."
        ),
    )
    parser.add_argument(
        "--exclude-unmapped-from-outcome",
        action="store_true",
        default=True,
        help="Exclude unmapped_authorship class from acceptance-rate denominators.",
    )
    parser.add_argument(
        "--include-unmapped-in-outcome",
        action="store_true",
        help="Override and include unmapped_authorship class in acceptance-rate denominators.",
    )
    return parser.parse_args()


def fetch_dataframes(db_connection):
    import pandas as pd

    user_posts_query = """
        SELECT
            u.user_pk,
            u.platform,
            u.user_platform_id,
            u.username_pid,
            COUNT(p.post_pk) AS post_count
        FROM users u
        JOIN posts p ON p.user_pk = u.user_pk
        GROUP BY
            u.user_pk,
            u.platform,
            u.user_platform_id,
            u.username_pid
    """
    user_posts_df = pd.read_sql_query(user_posts_query, db_connection)

    proposal_user_posts_query = """
        SELECT
            t.proposal_number,
            p.user_pk,
            COUNT(p.post_pk) AS post_count
        FROM threads t
        JOIN posts p ON p.thread_pk = t.thread_pk
        WHERE t.proposal_number IS NOT NULL
            AND p.user_pk IS NOT NULL
        GROUP BY
            t.proposal_number,
            p.user_pk
    """
    proposal_user_posts_df = pd.read_sql_query(proposal_user_posts_query, db_connection)

    proposal_authors_query = """
        SELECT
            pa.proposal_number,
            pa.author_name_raw,
            pa.author_name_norm
        FROM proposal_authors pa
    """
    proposal_authors_df = pd.read_sql_query(proposal_authors_query, db_connection)

    proposals_query = """
        SELECT
            p.proposal_number,
            p.title,
            p.status,
            p.status_label_binary,
            p.type,
            p.category
        FROM proposals p
    """
    proposals_df = pd.read_sql_query(proposals_query, db_connection)

    return user_posts_df, proposal_user_posts_df, proposal_authors_df, proposals_df


def build_actor_labels(users_df):
    labels = []
    for row in users_df.itertuples(index=False):
        labels.append(
            actor_label_from_pid(
                username_pid=row.username_pid,
                user_pk=row.user_pk,
            )
        )
    users_df = users_df.copy()
    users_df["actor_label"] = labels
    return users_df


def build_cohort(users_df, threshold: float):
    import pandas as pd

    if users_df.empty:
        return users_df.copy(), set()

    sorted_df = users_df.sort_values(["post_count", "user_pk"], ascending=[False, True]).reset_index(drop=True)
    total_posts = float(sorted_df["post_count"].sum())
    sorted_df["post_share"] = sorted_df["post_count"] / total_posts if total_posts > 0 else 0.0
    sorted_df["cumulative_post_share"] = sorted_df["post_share"].cumsum()
    sorted_df["rank_by_posts"] = sorted_df.index + 1

    cohort_mask = sorted_df["cumulative_post_share"] <= threshold
    if not cohort_mask.any() and len(sorted_df) > 0:
        cohort_mask = pd.Series([False] * len(sorted_df))

    crossing_idx = sorted_df.index[sorted_df["cumulative_post_share"] >= threshold]
    if len(crossing_idx) > 0:
        cohort_mask.iloc[: int(crossing_idx[0]) + 1] = True

    sorted_df["is_nakamoto_cohort"] = cohort_mask
    sorted_df["actor_class"] = sorted_df["is_nakamoto_cohort"].map(
        {True: "elite", False: "long_tail"}
    )
    cohort_user_ids = set(sorted_df.loc[sorted_df["is_nakamoto_cohort"], "user_pk"].astype(int).tolist())
    return sorted_df, cohort_user_ids

def extract_author_pid(author_name_norm: Any, author_name_raw: Any) -> str:
    pid_from_norm = normalize_pid(author_name_norm)
    if pid_from_norm:
        return pid_from_norm
    pid_from_raw = normalize_pid(author_name_raw)
    if pid_from_raw:
        return pid_from_raw
    return ""


def build_author_mapping_exact(proposal_authors_df, users_df, cohort_user_ids: set[int]):
    import pandas as pd

    users_lookup = {}
    for row in users_df.itertuples(index=False):
        pid = normalize_pid(getattr(row, "username_pid", None))
        if not pid:
            continue
        users_lookup.setdefault(pid, []).append(row)

    mapping_rows: list[dict[str, Any]] = []
    for row in proposal_authors_df.itertuples(index=False):
        author_pid = extract_author_pid(row.author_name_norm, row.author_name_raw)
        matches = users_lookup.get(author_pid, [])
        author_key = make_author_pid_key(author_pid) if author_pid else None
        if not matches:
            mapping_rows.append(
                {
                    "proposal_number": int(row.proposal_number),
                    "author_name_raw": None,
                    "author_name_norm": author_pid or None,
                    "author_key": author_key,
                    "matched_user_pk": None,
                    "matched_actor_label": None,
                    "matched_platform": None,
                    "is_elite_match": 0,
                    "mapping_method": "exact_pid",
                    "identity_id": None,
                }
            )
            continue

        for match in matches:
            user_pk = int(match.user_pk)
            mapping_rows.append(
                {
                    "proposal_number": int(row.proposal_number),
                    "author_name_raw": None,
                    "author_name_norm": author_pid,
                    "author_key": author_key,
                    "matched_user_pk": user_pk,
                    "matched_actor_label": match.actor_label,
                    "matched_platform": match.platform,
                    "is_elite_match": 1 if user_pk in cohort_user_ids else 0,
                    "mapping_method": "exact_pid",
                    "identity_id": None,
                }
            )

    return pd.DataFrame(mapping_rows)


def build_author_mapping_identity_links(db_connection, proposal_authors_df, users_df, cohort_user_ids: set[int]):
    import pandas as pd

    cursor = db_connection.cursor()
    cursor.execute(
        """
        SELECT
            identity_id,
            user_platform_id_or_author_key
        FROM identity_links
        WHERE review_state = 'approved'
          AND (
                user_platform_id_or_author_key LIKE 'author_pid:%'
                OR user_platform_id_or_author_key LIKE 'user_pid:%'
          )
        """
    )
    link_rows = cursor.fetchall()

    links_by_identity: dict[int, dict[str, set[str]]] = {}
    for identity_id, raw_key in link_rows:
        key = str(raw_key)
        bucket = links_by_identity.setdefault(int(identity_id), {"author_pids": set(), "user_pids": set()})
        if key.startswith("author_pid:"):
            pid = normalize_pid(key.split(":", 1)[1])
            if pid:
                bucket["author_pids"].add(pid)
        elif key.startswith("user_pid:"):
            pid = parse_user_pid_key(key)
            if pid:
                bucket["user_pids"].add(pid)

    author_to_links: dict[str, list[dict[str, Any]]] = {}
    for identity_id, values in links_by_identity.items():
        matched_pids = sorted(values["author_pids"].intersection(values["user_pids"]))
        for pid in matched_pids:
            author_to_links.setdefault(pid, []).append(
                {
                    "identity_id": int(identity_id),
                    "author_pid": pid,
                    "user_pid": pid,
                }
            )

    users_lookup: dict[str, list[Any]] = {}
    for row in users_df.itertuples(index=False):
        pid = normalize_pid(getattr(row, "username_pid", None))
        if pid:
            users_lookup.setdefault(pid, []).append(row)

    mapping_rows: list[dict[str, Any]] = []
    for row in proposal_authors_df.itertuples(index=False):
        author_pid = extract_author_pid(row.author_name_norm, row.author_name_raw)
        pid_key = make_author_pid_key(author_pid) if author_pid else None
        links = author_to_links.get(author_pid, []) if author_pid else []
        if not links:
            mapping_rows.append(
                {
                    "proposal_number": int(row.proposal_number),
                    "author_name_raw": None,
                    "author_name_norm": author_pid or None,
                    "author_key": pid_key,
                    "matched_user_pk": None,
                    "matched_actor_label": None,
                    "matched_platform": None,
                    "is_elite_match": 0,
                    "mapping_method": "identity_links_missing_exact_pid_pair",
                    "identity_id": None,
                }
            )
            continue

        wrote_user_mapping = False
        for link in links:
            matched_rows = users_lookup.get(link["user_pid"], [])
            if not matched_rows:
                continue
            for user_row in matched_rows:
                user_pk = int(user_row.user_pk)
                matched_actor_label = (
                    actor_label_from_pid(
                        username_pid=user_row.username_pid,
                        user_pk=user_row.user_pk,
                    )
                )
                mapping_rows.append(
                    {
                        "proposal_number": int(row.proposal_number),
                        "author_name_raw": None,
                        "author_name_norm": author_pid,
                        "author_key": pid_key,
                        "matched_user_pk": user_pk,
                        "matched_actor_label": matched_actor_label,
                        "matched_platform": user_row.platform,
                        "is_elite_match": 1 if user_pk in cohort_user_ids else 0,
                        "mapping_method": "identity_links_exact_pid",
                        "identity_id": int(link["identity_id"]),
                    }
                )
                wrote_user_mapping = True

        if not wrote_user_mapping:
            mapping_rows.append(
                {
                    "proposal_number": int(row.proposal_number),
                    "author_name_raw": None,
                    "author_name_norm": author_pid or None,
                    "author_key": pid_key,
                    "matched_user_pk": None,
                    "matched_actor_label": None,
                    "matched_platform": None,
                    "is_elite_match": 0,
                    "mapping_method": "identity_links_exact_pid_missing_user_row",
                    "identity_id": int(links[0]["identity_id"]),
                }
            )

    return pd.DataFrame(mapping_rows)


def classify_proposals(
    proposals_df,
    proposal_user_posts_df,
    author_mapping_df,
    cohort_user_ids: set[int],
    sponsor_threshold: float,
    min_elite_posts: int,
):
    import pandas as pd

    posts_df = proposal_user_posts_df.copy()
    posts_df["is_elite_user"] = posts_df["user_pk"].isin(cohort_user_ids)

    activity_df = (
        posts_df.groupby("proposal_number", as_index=False)
        .agg(
            total_posts=("post_count", "sum"),
            number_of_unique_participants=("user_pk", "nunique"),
            elite_posts=("post_count", lambda values: int(values[posts_df.loc[values.index, "is_elite_user"]].sum())),
            elite_unique_participants=("is_elite_user", "sum"),
        )
    )
    activity_df["elite_post_share"] = activity_df["elite_posts"] / activity_df["total_posts"]
    activity_df["non_elite_posts"] = activity_df["total_posts"] - activity_df["elite_posts"]

    mapped = author_mapping_df[author_mapping_df["matched_user_pk"].notna()].copy()
    author_flags = (
        mapped.groupby("proposal_number", as_index=False)
        .agg(
            has_mapped_author=("matched_user_pk", lambda values: 1),
            has_elite_author=("is_elite_match", "max"),
        )
    )
    if author_flags.empty:
        author_flags = pd.DataFrame(
            columns=["proposal_number", "has_mapped_author", "has_elite_author"]
        )

    merged = proposals_df.merge(activity_df, on="proposal_number", how="left")
    merged = merged.merge(author_flags, on="proposal_number", how="left")

    merged["total_posts"] = merged["total_posts"].fillna(0).astype(int)
    merged["number_of_unique_participants"] = merged["number_of_unique_participants"].fillna(0).astype(int)
    merged["elite_posts"] = merged["elite_posts"].fillna(0).astype(int)
    merged["elite_post_share"] = merged["elite_post_share"].fillna(0.0)
    merged["non_elite_posts"] = merged["non_elite_posts"].fillna(0).astype(int)
    merged["has_mapped_author"] = merged["has_mapped_author"].fillna(0).astype(int)
    merged["has_elite_author"] = merged["has_elite_author"].fillna(0).astype(int)

    classifications = []
    for row in merged.itertuples(index=False):
        if row.has_mapped_author != 1:
            class_label = "unmapped_authorship"
        elif row.has_elite_author == 1:
            class_label = "elite_authored"
        elif (
            row.has_mapped_author == 1
            and row.elite_posts >= min_elite_posts
            and row.elite_post_share >= sponsor_threshold
        ):
            class_label = "long_tail_authored_elite_sponsored"
        else:
            class_label = "long_tail_authored"
        classifications.append(class_label)

    merged["proposal_class"] = classifications
    return merged


def build_outcome_comparison(classified_df, *, exclude_unmapped_from_outcome: bool):
    import pandas as pd

    modeled_df = classified_df.copy()
    if exclude_unmapped_from_outcome:
        modeled_df = modeled_df[modeled_df["proposal_class"] != "unmapped_authorship"].copy()

    labeled_df = modeled_df[modeled_df["status_label_binary"].isin(["accepted", "rejected"])].copy()
    summary = (
        classified_df.groupby("proposal_class", as_index=False)
        .agg(total_proposals=("proposal_number", "count"))
        .merge(
            labeled_df.groupby("proposal_class", as_index=False).agg(
                labeled_outcomes=("proposal_number", "count"),
                accepted_count=("status_label_binary", lambda values: int((values == "accepted").sum())),
                rejected_count=("status_label_binary", lambda values: int((values == "rejected").sum())),
            ),
            on="proposal_class",
            how="left",
        )
    )
    summary["labeled_outcomes"] = summary["labeled_outcomes"].fillna(0).astype(int)
    summary["accepted_count"] = summary["accepted_count"].fillna(0).astype(int)
    summary["rejected_count"] = summary["rejected_count"].fillna(0).astype(int)
    summary["acceptance_rate"] = summary.apply(
        lambda row: (row["accepted_count"] / row["labeled_outcomes"]) if row["labeled_outcomes"] > 0 else float("nan"),
        axis=1,
    )
    return summary.sort_values("proposal_class")


def save_plots(cohort_df, outcome_df, output_dir: Path, threshold: float):
    import matplotlib.pyplot as plt

    if not cohort_df.empty:
        plt.figure(figsize=(9, 6))
        plt.plot(cohort_df["rank_by_posts"], cohort_df["cumulative_post_share"], color="#1f77b4")
        plt.axhline(threshold, linestyle="--", color="#d62728", label=f"Threshold {threshold:.0%}")
        cohort_size = int(cohort_df["is_nakamoto_cohort"].sum())
        if cohort_size > 0:
            cutoff_share = float(cohort_df.iloc[cohort_size - 1]["cumulative_post_share"])
            plt.axvline(cohort_size, linestyle=":", color="#2ca02c", label=f"Cohort size {cohort_size}")
            plt.scatter([cohort_size], [cutoff_share], color="#2ca02c")
        plt.xlabel("Users ranked by post volume")
        plt.ylabel("Cumulative share of posts")
        plt.title("Nakamoto Cohort Definition Curve")
        plt.legend()
        plt.grid(alpha=0.2)
        plt.tight_layout()
        plt.savefig(output_dir / "nakamoto_cohort_cumulative_curve.png", dpi=150)
        plt.close()

    if not outcome_df.empty:
        rates = outcome_df.dropna(subset=["acceptance_rate"])
        if not rates.empty:
            plt.figure(figsize=(9, 6))
            plt.bar(rates["proposal_class"], rates["acceptance_rate"])
            plt.ylabel("Acceptance Rate")
            plt.xlabel("Proposal Class")
            plt.title("Acceptance Rate by Cohort-Based Proposal Class")
            plt.xticks(rotation=20, ha="right")
            plt.ylim(0, 1)
            plt.grid(axis="y", alpha=0.2)
            plt.tight_layout()
            plt.savefig(output_dir / "acceptance_rate_by_proposal_class.png", dpi=150)
            plt.close()

        plt.figure(figsize=(9, 6))
        plt.bar(outcome_df["proposal_class"], outcome_df["total_proposals"])
        plt.ylabel("Proposal Count")
        plt.xlabel("Proposal Class")
        plt.title("Proposal Counts by Cohort-Based Class")
        plt.xticks(rotation=20, ha="right")
        plt.grid(axis="y", alpha=0.2)
        plt.tight_layout()
        plt.savefig(output_dir / "proposal_count_by_class.png", dpi=150)
        plt.close()


def main() -> None:
    args = parse_args()

    try:
        import pandas as pd  # noqa: F401
    except ImportError as exc:
        raise RuntimeError(
            "Missing dependencies. Install requirements before running analyze_nakamoto_cohort_influence.py."
        ) from exc

    db_path = resolve_db_path(args.db_path)
    output_dir = Path(args.output_dir)
    if not output_dir.is_absolute():
        output_dir = (PROJECT_ROOT / output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    exclude_unmapped_from_outcome = bool(args.exclude_unmapped_from_outcome)
    if args.include_unmapped_in_outcome:
        exclude_unmapped_from_outcome = False

    db_connection = connect_ro(db_path)
    try:
        users_df, proposal_user_posts_df, proposal_authors_df, proposals_df = fetch_dataframes(db_connection)
        if users_df.empty:
            raise RuntimeError("No user/post data available for cohort analysis.")

        import pandas as pd

        users_df = build_actor_labels(users_df)
        cohort_df, cohort_user_ids = build_cohort(users_df, args.cohort_threshold)
        cohort_export_df = cohort_df.drop(columns=["user_platform_id"], errors="ignore")
        cohort_export_df.to_csv(output_dir / "nakamoto_cohort_users.csv", index=False)

        if args.mapping_source == "identity_links":
            author_mapping_df = build_author_mapping_identity_links(
                db_connection=db_connection,
                proposal_authors_df=proposal_authors_df,
                users_df=users_df,
                cohort_user_ids=cohort_user_ids,
            )
        else:
            author_mapping_df = build_author_mapping_exact(
                proposal_authors_df=proposal_authors_df,
                users_df=users_df,
                cohort_user_ids=cohort_user_ids,
            )
    finally:
        db_connection.close()

    author_mapping_df.to_csv(output_dir / "proposal_author_user_mapping.csv", index=False)

    classified_df = classify_proposals(
        proposals_df=proposals_df,
        proposal_user_posts_df=proposal_user_posts_df,
        author_mapping_df=author_mapping_df,
        cohort_user_ids=cohort_user_ids,
        sponsor_threshold=args.sponsor_threshold,
        min_elite_posts=args.min_elite_posts,
    )
    classified_df.to_csv(output_dir / "proposal_cohort_classification.csv", index=False)

    outcome_df = build_outcome_comparison(
        classified_df,
        exclude_unmapped_from_outcome=exclude_unmapped_from_outcome,
    )
    outcome_df.to_csv(output_dir / "proposal_outcome_comparison.csv", index=False)

    save_plots(
        cohort_df=cohort_df,
        outcome_df=outcome_df,
        output_dir=output_dir,
        threshold=args.cohort_threshold,
    )

    summary_payload = {
        "generated_at": utc_now_iso(),
        "db_path": str(db_path),
        "output_dir": str(output_dir),
        "cohort_threshold": args.cohort_threshold,
        "sponsor_threshold": args.sponsor_threshold,
        "min_elite_posts": args.min_elite_posts,
        "mapping_source": args.mapping_source,
        "exclude_unmapped_from_outcome": exclude_unmapped_from_outcome,
        "total_users_with_posts": int(len(cohort_df)),
        "cohort_size": int(cohort_df["is_nakamoto_cohort"].sum()),
        "cohort_post_share": float(
            cohort_df.loc[cohort_df["is_nakamoto_cohort"], "post_share"].sum()
            if not cohort_df.empty
            else 0.0
        ),
        "classified_proposals": int(len(classified_df)),
        "labeled_outcome_proposals": int(
            (
                classified_df[
                    classified_df["proposal_class"] != "unmapped_authorship"
                    if exclude_unmapped_from_outcome
                    else classified_df.index.notna()
                ]["status_label_binary"].isin(["accepted", "rejected"])
            ).sum()
        ),
        "proposal_class_counts": {
            str(key): int(value)
            for key, value in classified_df["proposal_class"].value_counts().to_dict().items()
        },
        "mapped_author_rows": int(author_mapping_df["matched_user_pk"].notna().sum()),
        "mapped_author_proposals": int(
            author_mapping_df.loc[author_mapping_df["matched_user_pk"].notna(), "proposal_number"].nunique()
        ),
    }
    (output_dir / "nakamoto_cohort_run_summary.json").write_text(
        json.dumps(summary_payload, indent=2),
        encoding="utf-8",
    )

    print(
        "[analyze_nakamoto_cohort_influence] Complete. cohort_size={cohort_size} proposals={proposals}".format(
            cohort_size=summary_payload["cohort_size"],
            proposals=summary_payload["classified_proposals"],
        )
    )


if __name__ == "__main__":
    main()
