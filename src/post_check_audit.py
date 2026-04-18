from __future__ import annotations

import argparse
import json
import math
import sqlite3
from collections import defaultdict
from pathlib import Path

import pandas as pd

from analyze_rq2_network_structure import (
    add_actor_labels,
    build_graph_from_edges,
    fetch_authors,
    fetch_global_edges,
    fetch_users,
    pagerank_table_from_graph,
)
from project_utils import PROJECT_ROOT, resolve_db_path, utc_now_iso


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run post-check Chapter 4 audit diagnostics.")
    parser.add_argument("--db-path", default=None)
    parser.add_argument("--output-root", default="analysis_outputs_post_check")
    parser.add_argument("--legacy-output-root", default="analysis_outputs")
    parser.add_argument("--overlap-top-n", type=int, default=50)
    return parser.parse_args()


def wilson_interval(successes: int, total: int, z: float = 1.959963984540054) -> tuple[float, float]:
    if total <= 0:
        return float("nan"), float("nan")
    phat = successes / total
    denom = 1.0 + (z**2 / total)
    center = (phat + (z**2 / (2 * total))) / denom
    margin = (z / denom) * math.sqrt((phat * (1 - phat) / total) + (z**2 / (4 * total**2)))
    return center - margin, center + margin


def fisher_exact_two_sided(a: int, b: int, c: int, d: int) -> dict[str, float]:
    from math import comb

    row1 = a + b
    row2 = c + d
    col1 = a + c
    col2 = b + d
    total = row1 + row2

    def hypergeom_prob(x: int) -> float:
        return (comb(col1, x) * comb(col2, row1 - x)) / comb(total, row1)

    low = max(0, row1 - col2)
    high = min(row1, col1)
    observed = hypergeom_prob(a)
    p_two_sided = 0.0
    for x in range(low, high + 1):
        p = hypergeom_prob(x)
        if p <= observed + 1e-15:
            p_two_sided += p

    odds_ratio = float("inf") if (b == 0 or c == 0) and a * d > 0 else (
        (a * d) / (b * c) if b * c != 0 else 0.0
    )
    return {"odds_ratio": odds_ratio, "p_value_two_sided": p_two_sided}


def write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def proposal_coverage_by_year(conn: sqlite3.Connection) -> list[dict]:
    coverage = pd.read_sql_query(
        """
        WITH proposal_base AS (
            SELECT
                proposal_number,
                CASE
                    WHEN substr(trim(created_date), 1, 4) GLOB '[0-9][0-9][0-9][0-9]'
                    THEN CAST(substr(trim(created_date), 1, 4) AS INTEGER)
                    ELSE NULL
                END AS year,
                discussion_url
            FROM proposals
        ),
        thread_flags AS (
            SELECT DISTINCT proposal_number
            FROM threads
            WHERE proposal_number IS NOT NULL
        )
        SELECT
            pb.year,
            COUNT(*) AS proposals_created,
            SUM(CASE WHEN pb.discussion_url IS NOT NULL AND TRIM(pb.discussion_url) <> '' THEN 1 ELSE 0 END) AS proposals_with_discussion_url,
            SUM(CASE WHEN tf.proposal_number IS NOT NULL THEN 1 ELSE 0 END) AS proposals_with_scraped_threads
        FROM proposal_base pb
        LEFT JOIN thread_flags tf
          ON tf.proposal_number = pb.proposal_number
        WHERE pb.year IS NOT NULL
        GROUP BY pb.year
        ORDER BY pb.year
        """,
        conn,
    )
    latest_year = int(coverage["year"].max()) if not coverage.empty else None
    coverage["partial_year"] = coverage["year"].eq(latest_year)
    return coverage.to_dict(orient="records")


def baseline_compare(legacy_root: Path, output_root: Path) -> dict:
    legacy_summary = json.loads((legacy_root / "rq1_baseline" / "overall" / "summary.json").read_text(encoding="utf-8"))
    new_summary = json.loads((output_root / "rq1_baseline" / "overall" / "summary.json").read_text(encoding="utf-8"))
    keys = [
        "nodes",
        "edges",
        "density_directed",
        "louvain_community_count",
        "louvain_modularity",
    ]
    rows = {}
    for key in keys:
        rows[key] = {
            "old": legacy_summary.get(key),
            "new": new_summary.get(key),
        }
    return rows


def overlap_diagnostics(conn: sqlite3.Connection, *, top_n: int) -> dict:
    platforms = ["magicians", "github"]
    users_df = add_actor_labels(fetch_users(conn, platforms=platforms))
    global_edges_df = fetch_global_edges(conn, platforms=platforms)
    authors_df = fetch_authors(conn)
    global_graph = build_graph_from_edges(global_edges_df)
    pagerank_df = pagerank_table_from_graph(global_graph, users_df)

    top_authors = authors_df.head(int(top_n)).copy()
    top_discussion = pagerank_df.head(int(top_n)).copy()

    author_pid_set = set(top_authors["author_pid"].dropna().astype(str))
    discussion_pid_set = set(top_discussion["username_pid"].dropna().astype(str))
    user_pid_set = set(users_df["username_pid"].dropna().astype(str))

    post_pid_set = set(
        pd.read_sql_query(
            """
            SELECT DISTINCT u.username_pid
            FROM users u
            JOIN posts p ON p.user_pk = u.user_pk
            WHERE u.username_pid IS NOT NULL
              AND TRIM(u.username_pid) <> ''
            """,
            conn,
        )["username_pid"].astype(str)
    )

    identity_rows = pd.read_sql_query(
        """
        SELECT identity_id, user_platform_id_or_author_key
        FROM identity_links
        WHERE review_state = 'approved'
          AND (
                user_platform_id_or_author_key LIKE 'author_pid:%'
                OR user_platform_id_or_author_key LIKE 'user_pid:%'
          )
        """,
        conn,
    )
    identity_groups: dict[int, set[str]] = defaultdict(set)
    for row in identity_rows.itertuples(index=False):
        identity_groups[int(row.identity_id)].add(str(row.user_platform_id_or_author_key))

    top_author_identity_link_matches = 0
    exact_identity_link_matches = 0
    cross_pid_identity_link_matches = 0
    for pid in author_pid_set:
        author_key = f"author_pid:{pid}"
        for keys in identity_groups.values():
            if author_key not in keys:
                continue
            user_pids = sorted(key.split(":", 1)[1] for key in keys if key.startswith("user_pid:"))
            if user_pids:
                top_author_identity_link_matches += 1
                if pid in user_pids:
                    exact_identity_link_matches += 1
                elif any(user_pids):
                    cross_pid_identity_link_matches += 1
                break

    same_pid_pairs = 0
    diff_pid_pairs = 0
    diff_examples = []
    for identity_id, keys in identity_groups.items():
        author_pids = sorted(key.split(":", 1)[1] for key in keys if key.startswith("author_pid:"))
        user_pids = sorted(key.split(":", 1)[1] for key in keys if key.startswith("user_pid:"))
        for author_pid in author_pids:
            for user_pid in user_pids:
                if author_pid == user_pid:
                    same_pid_pairs += 1
                else:
                    diff_pid_pairs += 1
                    if len(diff_examples) < 10:
                        diff_examples.append(
                            {
                                "identity_id": int(identity_id),
                                "author_pid": author_pid,
                                "user_pid": user_pid,
                            }
                        )

    intersection = sorted(author_pid_set.intersection(discussion_pid_set))
    verdict = "trustworthy_exact_pid_zero_overlap"
    if len(intersection) != 0:
        verdict = "nonzero_overlap"
    elif len(author_pid_set.intersection(user_pid_set)) <= 2:
        verdict = "zero_overlap_due_to_mapping_sparsity_and_true_separation_under_exact_pid"
    if diff_pid_pairs > 0:
        verdict += "_with_legacy_identity_link_contamination_present"

    return {
        "top_n": int(top_n),
        "top_author_pids": int(len(author_pid_set)),
        "top_discussion_pids": int(len(discussion_pid_set)),
        "intersection_size": int(len(intersection)),
        "intersection_pids": intersection,
        "top_author_pids_present_in_users": int(len(author_pid_set.intersection(user_pid_set))),
        "top_author_pids_present_in_posts": int(len(author_pid_set.intersection(post_pid_set))),
        "top_author_pids_with_any_identity_link_user_pid": int(top_author_identity_link_matches),
        "top_author_pids_with_exact_same_pid_identity_link": int(exact_identity_link_matches),
        "top_author_pids_with_cross_pid_identity_link_only": int(cross_pid_identity_link_matches),
        "available_user_pid_count": int(len(user_pid_set)),
        "mapped_discussion_user_pid_count": int(len(discussion_pid_set)),
        "identity_links_same_pid_pairs": int(same_pid_pairs),
        "identity_links_diff_pid_pairs": int(diff_pid_pairs),
        "identity_links_diff_pid_examples": diff_examples,
        "verdict": verdict,
    }


def nakamoto_stats(output_root: Path) -> dict:
    outcome_df = pd.read_csv(output_root / "nakamoto_cohort_influence" / "proposal_outcome_comparison.csv")
    run_summary = json.loads(
        (output_root / "nakamoto_cohort_influence" / "nakamoto_cohort_run_summary.json").read_text(encoding="utf-8")
    )
    classes = {}
    for row in outcome_df.itertuples(index=False):
        row_dict = {
            "total_proposals": int(row.total_proposals),
            "labeled_outcomes": int(row.labeled_outcomes),
            "accepted_count": int(row.accepted_count),
            "rejected_count": int(row.rejected_count),
            "acceptance_rate": float(row.acceptance_rate) if not pd.isna(row.acceptance_rate) else float("nan"),
        }
        if row_dict["labeled_outcomes"] > 0:
            low, high = wilson_interval(row_dict["accepted_count"], row_dict["labeled_outcomes"])
            row_dict["wilson_95_low"] = low
            row_dict["wilson_95_high"] = high
        classes[str(row.proposal_class)] = row_dict

    elite = classes["elite_authored"]
    long_tail = classes["long_tail_authored"]
    sponsored = classes["long_tail_authored_elite_sponsored"]

    return {
        "mapping_source": run_summary.get("mapping_source"),
        "class_summary": classes,
        "tests": {
            "elite_authored_vs_long_tail_authored": {
                "test": "Fisher exact test (two-sided)",
                **fisher_exact_two_sided(
                    elite["accepted_count"],
                    elite["rejected_count"],
                    long_tail["accepted_count"],
                    long_tail["rejected_count"],
                ),
            },
            "long_tail_authored_elite_sponsored_vs_long_tail_authored": {
                "test": "Fisher exact test (two-sided)",
                **fisher_exact_two_sided(
                    sponsored["accepted_count"],
                    sponsored["rejected_count"],
                    long_tail["accepted_count"],
                    long_tail["rejected_count"],
                ),
            },
        },
    }


def _corr_summary(df: pd.DataFrame, *, x_col: str, y_col: str) -> dict[str, float]:
    subset = df[[x_col, y_col]].dropna().copy()
    if len(subset) < 3:
        return {"n": int(len(subset)), "pearson": float("nan"), "spearman": float("nan")}
    ranked_x = subset[x_col].rank(method="average")
    ranked_y = subset[y_col].rank(method="average")
    return {
        "n": int(len(subset)),
        "pearson": float(subset[x_col].corr(subset[y_col], method="pearson")),
        "spearman": float(ranked_x.corr(ranked_y, method="pearson")),
    }


def _winsorize_upper(series: pd.Series, quantile: float) -> pd.Series:
    cap = float(series.quantile(quantile))
    return series.clip(upper=cap)


def bikeshedding_stats(output_root: Path) -> dict:
    metrics_df = pd.read_csv(output_root / "bikeshedding_effect" / "bikeshedding_proposal_metrics.csv")
    overall_df = pd.read_csv(output_root / "bikeshedding_effect" / "bikeshedding_correlations_overall.csv")
    grouped_df = pd.read_csv(output_root / "bikeshedding_effect" / "bikeshedding_correlations_by_group.csv")

    sample_sizes = (
        metrics_df.groupby("proposal_group", as_index=False)
        .agg(proposals=("proposal_number", "count"))
        .sort_values("proposal_group")
        .to_dict(orient="records")
    )

    fallback_mask = metrics_df["complexity_content_source"].eq("title_fallback")
    short_mask = metrics_df["word_count"] <= 25

    alt_specs = {
        "baseline_unique_participants": _corr_summary(
            metrics_df, x_col="complexity_score", y_col="number_of_unique_participants"
        ),
        "baseline_total_posts": _corr_summary(metrics_df, x_col="complexity_score", y_col="total_posts"),
        "exclude_title_fallback_unique_participants": _corr_summary(
            metrics_df.loc[~fallback_mask], x_col="complexity_score", y_col="number_of_unique_participants"
        ),
        "exclude_title_fallback_total_posts": _corr_summary(
            metrics_df.loc[~fallback_mask], x_col="complexity_score", y_col="total_posts"
        ),
        "exclude_short_text_unique_participants": _corr_summary(
            metrics_df.loc[~short_mask], x_col="complexity_score", y_col="number_of_unique_participants"
        ),
        "exclude_short_text_total_posts": _corr_summary(
            metrics_df.loc[~short_mask], x_col="complexity_score", y_col="total_posts"
        ),
    }

    winsor_df = metrics_df.copy()
    winsor_df["number_of_unique_participants"] = _winsorize_upper(
        winsor_df["number_of_unique_participants"].astype(float), 0.99
    )
    winsor_df["total_posts"] = _winsorize_upper(winsor_df["total_posts"].astype(float), 0.99)
    alt_specs["winsor_99_unique_participants"] = _corr_summary(
        winsor_df, x_col="complexity_score", y_col="number_of_unique_participants"
    )
    alt_specs["winsor_99_total_posts"] = _corr_summary(winsor_df, x_col="complexity_score", y_col="total_posts")

    log_df = metrics_df.copy()
    log_df["log_unique_participants"] = log_df["number_of_unique_participants"].astype(float).map(math.log1p)
    log_df["log_total_posts"] = log_df["total_posts"].astype(float).map(math.log1p)
    alt_specs["log_unique_participants"] = _corr_summary(
        log_df, x_col="complexity_score", y_col="log_unique_participants"
    )
    alt_specs["log_total_posts"] = _corr_summary(log_df, x_col="complexity_score", y_col="log_total_posts")

    baseline_spearman = float(
        overall_df.loc[
            (overall_df["complexity_metric"] == "complexity_score")
            & (overall_df["participation_metric"] == "total_posts"),
            "spearman_correlation",
        ].iloc[0]
    )
    strongest_alt = max(
        (abs(spec["spearman"]) for spec in alt_specs.values() if not math.isnan(spec["spearman"])),
        default=float("nan"),
    )
    material_change = bool(not math.isnan(strongest_alt) and abs(strongest_alt - abs(baseline_spearman)) > 0.1)

    return {
        "proposal_rows": int(len(metrics_df)),
        "title_fallback_rows": int(fallback_mask.sum()),
        "short_text_rows_le_25_words": int(short_mask.sum()),
        "overall_correlations": overall_df.to_dict(orient="records"),
        "group_correlations": grouped_df.to_dict(orient="records"),
        "sample_sizes": sample_sizes,
        "alternative_specifications": alt_specs,
        "material_change_under_robust_specs": material_change,
    }


def rq3_consistency(conn: sqlite3.Connection, legacy_root: Path) -> dict:
    macro_df = pd.read_csv(legacy_root / "RQ3" / "macro_metrics_yearly.csv")
    time_df = pd.read_csv(legacy_root / "RQ3" / "time_to_resolution_yearly.csv")
    max_dates = {
        "max_proposal_created_date": conn.execute("SELECT MAX(created_date) FROM proposals").fetchone()[0],
        "max_post_created_at": conn.execute("SELECT MAX(created_at) FROM posts").fetchone()[0],
        "max_interaction_timestamp": conn.execute("SELECT MAX(timestamp) FROM interactions").fetchone()[0],
    }
    final_2026_count = conn.execute(
        """
        SELECT COUNT(*)
        FROM proposals
        WHERE lower(trim(status)) = 'final'
          AND substr(trim(created_date), 1, 4) = '2026'
        """
    ).fetchone()[0]

    return {
        "macro_years": [int(year) for year in macro_df["year"].tolist()],
        "time_to_resolution_years": [int(year) for year in time_df["year_bucket"].tolist()],
        "time_to_resolution_counts": time_df[["year_bucket", "proposal_count"]].to_dict(orient="records"),
        "max_dates": max_dates,
        "has_partial_2026_macro_year": bool(2026 in set(macro_df["year"].tolist())),
        "has_2026_time_to_resolution_year": bool(2026 in set(time_df["year_bucket"].tolist())),
        "final_proposals_in_2026": int(final_2026_count),
        "verdict": (
            "rq3_outputs_consistent_keep_existing_outputs_mark_2026_partial"
            if int(final_2026_count) == 0
            else "rq3_outputs_may_need_rerun_for_2026_final_proposals"
        ),
    }


def main() -> None:
    args = parse_args()
    db_path = resolve_db_path(args.db_path)
    output_root = Path(args.output_root)
    if not output_root.is_absolute():
        output_root = (PROJECT_ROOT / output_root).resolve()
    legacy_root = Path(args.legacy_output_root)
    if not legacy_root.is_absolute():
        legacy_root = (PROJECT_ROOT / legacy_root).resolve()
    output_root.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    try:
        coverage_rows = proposal_coverage_by_year(conn)
        overlap_payload = overlap_diagnostics(conn, top_n=int(args.overlap_top_n))
        rq3_payload = rq3_consistency(conn, legacy_root)
    finally:
        conn.close()

    coverage_df = pd.DataFrame(coverage_rows)
    coverage_df.to_csv(output_root / "proposal_coverage_by_year.csv", index=False)

    baseline_payload = baseline_compare(legacy_root, output_root)
    nakamoto_payload = nakamoto_stats(output_root)
    bikeshedding_payload = bikeshedding_stats(output_root)

    write_json(output_root / "baseline_post_check_compare.json", baseline_payload)
    write_json(output_root / "authorship_discussion_overlap_diagnostics.json", overlap_payload)
    write_json(output_root / "nakamoto_post_check_stats.json", nakamoto_payload)
    write_json(output_root / "bikeshedding_post_check_stats.json", bikeshedding_payload)
    write_json(output_root / "rq3_consistency_post_check.json", rq3_payload)

    summary_payload = {
        "generated_at": utc_now_iso(),
        "db_path": str(db_path),
        "output_root": str(output_root),
        "baseline_compare": baseline_payload,
        "proposal_coverage_rows": int(len(coverage_rows)),
        "overlap_verdict": overlap_payload["verdict"],
        "nakamoto_mapping_source": nakamoto_payload["mapping_source"],
        "bikeshedding_material_change_under_robust_specs": bikeshedding_payload["material_change_under_robust_specs"],
        "rq3_verdict": rq3_payload["verdict"],
    }
    write_json(output_root / "post_check_summary.json", summary_payload)
    print(json.dumps(summary_payload, indent=2))


if __name__ == "__main__":
    main()
