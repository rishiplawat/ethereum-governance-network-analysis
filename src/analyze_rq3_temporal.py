from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any, Optional

from project_utils import (
    PROJECT_ROOT,
    actor_label_from_pid,
    connect_ro,
    resolve_db_path,
    utc_now_iso,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run RQ3 temporal analyses: yearly PageRank, inequality, macro growth, and elite churn."
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="Path to SQLite database (default: project root eip_network.db or EIP_DB_PATH env var).",
    )
    parser.add_argument(
        "--output-dir",
        default="analysis_outputs/RQ3",
        help="Output directory for RQ3 temporal analysis artifacts.",
    )
    parser.add_argument(
        "--platforms",
        default="magicians,github",
        help="Comma-separated platforms to include.",
    )
    parser.add_argument(
        "--start-year",
        type=int,
        default=None,
        help="Optional inclusive lower year bound.",
    )
    parser.add_argument(
        "--end-year",
        type=int,
        default=None,
        help="Optional inclusive upper year bound.",
    )
    parser.add_argument(
        "--top-k-pagerank",
        type=int,
        default=10,
        help="Top-k actors to export per year for bureaucratisation slices.",
    )
    parser.add_argument(
        "--top-k-elite",
        type=int,
        default=20,
        help="Top-k actors per year used for elite churn analysis.",
    )
    return parser.parse_args()


def parse_csv_list(raw_value: str) -> list[str]:
    return [value.strip().lower() for value in raw_value.split(",") if value.strip()]


def sql_in_clause(values: list[str]) -> tuple[str, list[str]]:
    placeholders = ",".join("?" for _ in values)
    return f"({placeholders})", values


def safe_int_year(value: Any) -> Optional[int]:
    if value is None:
        return None
    text = str(value).strip()
    if len(text) < 4:
        return None
    year_text = text[:4]
    if not year_text.isdigit():
        return None
    return int(year_text)


def gini(values: list[float]) -> float:
    cleaned = [float(v) for v in values if v is not None and float(v) >= 0]
    if not cleaned:
        return 0.0
    total = sum(cleaned)
    if total <= 0:
        return 0.0
    sorted_vals = sorted(cleaned)
    n = len(sorted_vals)
    weighted_sum = 0.0
    for index, value in enumerate(sorted_vals, start=1):
        weighted_sum += index * value
    return (2.0 * weighted_sum) / (n * total) - (n + 1.0) / n


def label_for_user(row) -> str:
    return actor_label_from_pid(
        username_pid=row.get("username_pid"),
        user_pk=row.get("user_pk"),
    )


def fetch_dataframes(db_connection, *, platforms: list[str]):
    import pandas as pd

    platform_clause, platform_params = sql_in_clause(platforms)

    interactions_query = f"""
        SELECT
            i.platform,
            i.source_user_pk,
            i.target_user_pk,
            COALESCE(i.weight, 1) AS weight,
            i.timestamp
        FROM interactions i
        WHERE i.platform IN {platform_clause}
            AND i.source_user_pk IS NOT NULL
            AND i.target_user_pk IS NOT NULL
            AND i.timestamp IS NOT NULL
            AND TRIM(i.timestamp) <> ''
    """
    interactions_df = pd.read_sql_query(interactions_query, db_connection, params=platform_params)

    posts_yearly_query = f"""
        SELECT
            p.user_pk,
            p.created_at,
            COUNT(*) AS post_count
        FROM posts p
        WHERE p.platform IN {platform_clause}
            AND p.user_pk IS NOT NULL
            AND p.created_at IS NOT NULL
            AND TRIM(p.created_at) <> ''
        GROUP BY
            p.user_pk,
            p.created_at
    """
    # Keep query simple and robust across SQLite versions; aggregate to year in pandas.
    posts_df = pd.read_sql_query(posts_yearly_query, db_connection, params=platform_params)

    users_query = f"""
        SELECT
            u.user_pk,
            u.platform,
            u.username_pid
        FROM users u
        WHERE u.platform IN {platform_clause}
    """
    users_df = pd.read_sql_query(users_query, db_connection, params=platform_params)

    return interactions_df, posts_df, users_df


def build_year_slices(
    interactions_df,
    posts_df,
    *,
    start_year: Optional[int],
    end_year: Optional[int],
):
    interactions = interactions_df.copy()
    posts = posts_df.copy()

    interactions["year"] = interactions["timestamp"].map(safe_int_year)
    posts["year"] = posts["created_at"].map(safe_int_year)

    interactions = interactions[interactions["year"].notna()].copy()
    posts = posts[posts["year"].notna()].copy()
    interactions["year"] = interactions["year"].astype(int)
    posts["year"] = posts["year"].astype(int)

    year_candidates = sorted(set(interactions["year"].tolist()) | set(posts["year"].tolist()))
    if start_year is not None:
        year_candidates = [year for year in year_candidates if year >= int(start_year)]
    if end_year is not None:
        year_candidates = [year for year in year_candidates if year <= int(end_year)]

    interactions = interactions[interactions["year"].isin(year_candidates)].copy()
    posts = posts[posts["year"].isin(year_candidates)].copy()
    return interactions, posts, year_candidates


def build_yearly_graph_metrics(interactions_df, users_df):
    import networkx as nx
    import pandas as pd

    user_meta = users_df.copy()
    user_meta["actor_label"] = user_meta.apply(label_for_user, axis=1)
    user_meta = user_meta.drop_duplicates(subset=["user_pk"])
    user_map = user_meta.set_index("user_pk").to_dict(orient="index")

    pagerank_rows: list[dict[str, Any]] = []
    yearly_macro_rows: list[dict[str, Any]] = []

    for year in sorted(interactions_df["year"].unique().tolist()):
        year_df = interactions_df[interactions_df["year"] == year]
        if year_df.empty:
            continue

        edge_df = (
            year_df.groupby(["source_user_pk", "target_user_pk"], as_index=False)
            .agg(weight=("weight", "sum"), interaction_rows=("weight", "count"))
        )

        graph = nx.DiGraph()
        for edge in edge_df.itertuples(index=False):
            graph.add_edge(
                int(edge.source_user_pk),
                int(edge.target_user_pk),
                weight=float(edge.weight),
                interaction_rows=int(edge.interaction_rows),
            )

        if graph.number_of_nodes() == 0:
            continue

        try:
            pagerank_scores = nx.pagerank(graph, weight="weight")
        except Exception:
            from networkx.algorithms.link_analysis.pagerank_alg import _pagerank_python

            pagerank_scores = _pagerank_python(graph, weight="weight")

        ranked = sorted(pagerank_scores.items(), key=lambda item: item[1], reverse=True)
        for rank, (user_pk, score) in enumerate(ranked, start=1):
            meta = user_map.get(int(user_pk), {})
            pagerank_rows.append(
                {
                    "year": int(year),
                    "rank": int(rank),
                    "user_pk": int(user_pk),
                    "platform": meta.get("platform"),
                    "username_pid": meta.get("username_pid"),
                    "actor_label": meta.get(
                        "actor_label",
                        actor_label_from_pid(username_pid=None, user_pk=int(user_pk)),
                    ),
                    "pagerank_score": float(score),
                }
            )

        yearly_macro_rows.append(
            {
                "year": int(year),
                "number_of_nodes": int(graph.number_of_nodes()),
                "number_of_unique_edges": int(graph.number_of_edges()),
                "number_of_edge_rows": int(len(year_df)),
                "total_interaction_weight": float(year_df["weight"].sum()),
                "network_density": float(nx.density(graph)),
            }
        )

    pagerank_df = pd.DataFrame(pagerank_rows)
    yearly_macro_df = pd.DataFrame(yearly_macro_rows).sort_values("year")
    return pagerank_df, yearly_macro_df


def build_yearly_gini(posts_df, interactions_df):
    import pandas as pd

    post_counts = (
        posts_df.groupby(["year", "user_pk"], as_index=False)
        .agg(post_count=("post_count", "sum"))
        .sort_values(["year", "user_pk"])
    )
    interaction_counts = (
        interactions_df.groupby(["year", "source_user_pk"], as_index=False)
        .agg(outgoing_interaction_weight=("weight", "sum"))
        .rename(columns={"source_user_pk": "user_pk"})
        .sort_values(["year", "user_pk"])
    )

    gini_rows: list[dict[str, Any]] = []
    years = sorted(set(post_counts["year"].tolist()) | set(interaction_counts["year"].tolist()))
    for year in years:
        posts_year = post_counts[post_counts["year"] == year]["post_count"].astype(float).tolist()
        outgoing_year = interaction_counts[
            interaction_counts["year"] == year
        ]["outgoing_interaction_weight"].astype(float).tolist()

        gini_rows.append(
            {
                "year": int(year),
                "active_users_posts": int(len(posts_year)),
                "active_users_outgoing_interactions": int(len(outgoing_year)),
                "gini_posts": float(gini(posts_year)) if posts_year else float("nan"),
                "gini_outgoing_interactions": float(gini(outgoing_year)) if outgoing_year else float("nan"),
            }
        )

    gini_df = pd.DataFrame(gini_rows).sort_values("year")
    return gini_df


def spearman_rank_corr_from_pairs(rank_pairs: list[tuple[int, int]]) -> float:
    import pandas as pd

    if len(rank_pairs) < 2:
        return float("nan")
    left = pd.Series([pair[0] for pair in rank_pairs], dtype=float)
    right = pd.Series([pair[1] for pair in rank_pairs], dtype=float)
    if left.nunique(dropna=True) < 2 or right.nunique(dropna=True) < 2:
        return float("nan")
    return float(left.corr(right, method="pearson"))


def build_elite_churn(top_k_df, *, top_k: int):
    import pandas as pd

    churn_rows: list[dict[str, Any]] = []
    years = sorted(top_k_df["year"].unique().tolist())
    for year_from, year_to in zip(years[:-1], years[1:]):
        left_df = top_k_df[top_k_df["year"] == year_from]
        right_df = top_k_df[top_k_df["year"] == year_to]
        left_users = left_df["user_pk"].tolist()
        right_users = right_df["user_pk"].tolist()
        left_set = set(left_users)
        right_set = set(right_users)
        retained = left_set.intersection(right_set)

        denominator = max(1, len(left_set))
        retention_rate = len(retained) / denominator
        churn_rate = 1.0 - retention_rate

        left_rank = {int(row.user_pk): int(row.rank) for row in left_df.itertuples(index=False)}
        right_rank = {int(row.user_pk): int(row.rank) for row in right_df.itertuples(index=False)}
        rank_pairs = []
        for user_pk in sorted(retained):
            rank_pairs.append((left_rank[user_pk], right_rank[user_pk]))
        spearman = spearman_rank_corr_from_pairs(rank_pairs)

        churn_rows.append(
            {
                "year_from": int(year_from),
                "year_to": int(year_to),
                "top_k": int(top_k),
                "retained_count": int(len(retained)),
                "retention_rate": float(retention_rate),
                "churn_rate": float(churn_rate),
                "rank_spearman": float(spearman) if not math.isnan(spearman) else float("nan"),
            }
        )

    return pd.DataFrame(churn_rows).sort_values(["year_from", "year_to"])


def save_plots(
    *,
    top10_df,
    gini_df,
    macro_df,
    churn_df,
    output_dir: Path,
) -> None:
    import matplotlib.pyplot as plt
    import numpy as np
    import pandas as pd

    if not top10_df.empty:
        heatmap_df = top10_df.copy()
        heatmap_df["rank_score"] = (11 - heatmap_df["rank"]).astype(float)
        actor_order = (
            heatmap_df.groupby("actor_label", as_index=False)
            .agg(appearances=("year", "count"), avg_rank=("rank", "mean"))
            .sort_values(["appearances", "avg_rank"], ascending=[False, True])["actor_label"]
            .tolist()
        )
        pivot = (
            heatmap_df.pivot_table(
                index="actor_label",
                columns="year",
                values="rank_score",
                aggfunc="max",
                fill_value=0.0,
            )
            .reindex(actor_order)
            .sort_index(axis=1)
        )
        if not pivot.empty:
            plt.figure(figsize=(12, max(6, len(pivot) * 0.28)))
            image = plt.imshow(pivot.values, aspect="auto", interpolation="nearest")
            plt.colorbar(image, label="Top-10 Rank Score (10=rank1, 1=rank10, 0=not in top10)")
            plt.xticks(ticks=np.arange(len(pivot.columns)), labels=[str(int(v)) for v in pivot.columns], rotation=45)
            plt.yticks(ticks=np.arange(len(pivot.index)), labels=pivot.index)
            plt.xlabel("Year")
            plt.ylabel("Actor")
            plt.title("Bureaucratisation Slice: Top-10 PageRank Presence by Year")
            plt.tight_layout()
            plt.savefig(output_dir / "bureaucratisation_top10_heatmap.png", dpi=150)
            plt.close()

        yearly_top1 = top10_df[top10_df["rank"] == 1].sort_values("year")
        if not yearly_top1.empty:
            plt.figure(figsize=(10, 5))
            plt.plot(yearly_top1["year"], yearly_top1["pagerank_score"], marker="o")
            for row in yearly_top1.itertuples(index=False):
                plt.annotate(str(row.actor_label), (row.year, row.pagerank_score), fontsize=8, alpha=0.8)
            plt.xlabel("Year")
            plt.ylabel("Top-1 PageRank Score")
            plt.title("Yearly Top-1 PageRank Trend")
            plt.grid(alpha=0.2)
            plt.tight_layout()
            plt.savefig(output_dir / "bureaucratisation_top1_trend.png", dpi=150)
            plt.close()

    if not gini_df.empty:
        plt.figure(figsize=(10, 6))
        plt.plot(gini_df["year"], gini_df["gini_posts"], marker="o", label="Gini (posts)")
        plt.plot(
            gini_df["year"],
            gini_df["gini_outgoing_interactions"],
            marker="s",
            label="Gini (outgoing interactions)",
        )
        plt.xlabel("Year")
        plt.ylabel("Gini Coefficient")
        plt.title("Inequality Over Time")
        plt.ylim(0, 1)
        plt.grid(alpha=0.2)
        plt.legend()
        plt.tight_layout()
        plt.savefig(output_dir / "inequality_gini_over_time.png", dpi=150)
        plt.close()

    if not macro_df.empty:
        fig, axes = plt.subplots(3, 1, figsize=(11, 11), sharex=True)

        axes[0].plot(macro_df["year"], macro_df["number_of_nodes"], marker="o", color="#1f77b4")
        axes[0].set_ylabel("Number of Nodes")
        axes[0].set_title("Network Growth Over Time")
        axes[0].grid(alpha=0.2)

        axes[1].plot(macro_df["year"], macro_df["total_interaction_weight"], marker="o", color="#ff7f0e")
        axes[1].set_ylabel("Total Interaction Weight")
        axes[1].grid(alpha=0.2)

        axes[2].plot(macro_df["year"], macro_df["network_density"], marker="o", color="#2ca02c")
        axes[2].set_xlabel("Year")
        axes[2].set_ylabel("Network Density")
        axes[2].grid(alpha=0.2)

        plt.tight_layout()
        plt.savefig(output_dir / "macro_metrics_over_time.png", dpi=150)
        plt.close()

    if not churn_df.empty:
        plt.figure(figsize=(10, 6))
        plt.plot(churn_df["year_to"], churn_df["retention_rate"], marker="o", label="Retention Rate")
        plt.plot(churn_df["year_to"], churn_df["churn_rate"], marker="s", label="Churn Rate")
        if pd.notna(churn_df["rank_spearman"]).any():
            plt.plot(churn_df["year_to"], churn_df["rank_spearman"], marker="^", label="Rank Correlation")
        plt.xlabel("Year")
        plt.ylabel("Rate / Correlation")
        plt.title("Elite Churn and Rank Stability (Top-20 PageRank)")
        plt.ylim(-1, 1)
        plt.grid(alpha=0.2)
        plt.legend()
        plt.tight_layout()
        plt.savefig(output_dir / "elite_churn_retention_over_time.png", dpi=150)
        plt.close()


def main() -> None:
    args = parse_args()
    platforms = parse_csv_list(args.platforms)
    if not platforms:
        raise ValueError("No platforms provided. Use --platforms with at least one value.")

    try:
        import matplotlib.pyplot as plt  # noqa: F401
        import networkx as nx  # noqa: F401
        import numpy as np  # noqa: F401
        import pandas as pd  # noqa: F401
    except ImportError as exc:
        raise RuntimeError(
            "Missing dependencies. Install requirements before running analyze_rq3_temporal.py."
        ) from exc

    db_path = resolve_db_path(args.db_path)
    output_dir = Path(args.output_dir)
    if not output_dir.is_absolute():
        output_dir = (PROJECT_ROOT / output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    db_connection = connect_ro(db_path)
    try:
        interactions_df, posts_df, users_df = fetch_dataframes(db_connection, platforms=platforms)
    finally:
        db_connection.close()

    if interactions_df.empty:
        raise RuntimeError("No interactions found for selected platforms; cannot run RQ3 analyses.")

    interactions_df, posts_df, years = build_year_slices(
        interactions_df,
        posts_df,
        start_year=args.start_year,
        end_year=args.end_year,
    )
    if not years:
        raise RuntimeError("No valid yearly slices available after applying filters.")

    pagerank_all_df, macro_df = build_yearly_graph_metrics(interactions_df, users_df)
    top10_df = pagerank_all_df[pagerank_all_df["rank"] <= int(args.top_k_pagerank)].copy()
    top20_df = pagerank_all_df[pagerank_all_df["rank"] <= int(args.top_k_elite)].copy()

    gini_df = build_yearly_gini(posts_df, interactions_df)
    churn_df = build_elite_churn(top20_df, top_k=int(args.top_k_elite))

    pagerank_all_df.to_csv(output_dir / "bureaucratisation_yearly_pagerank_all.csv", index=False)
    top10_df.to_csv(output_dir / "bureaucratisation_yearly_top10_pagerank.csv", index=False)
    top20_df.to_csv(output_dir / "elite_churn_yearly_top20_pagerank.csv", index=False)
    gini_df.to_csv(output_dir / "inequality_yearly_gini.csv", index=False)
    macro_df.to_csv(output_dir / "macro_metrics_yearly.csv", index=False)
    churn_df.to_csv(output_dir / "elite_churn_yearly.csv", index=False)

    save_plots(
        top10_df=top10_df,
        gini_df=gini_df,
        macro_df=macro_df,
        churn_df=churn_df,
        output_dir=output_dir,
    )

    summary_payload = {
        "generated_at": utc_now_iso(),
        "db_path": str(db_path),
        "output_dir": str(output_dir),
        "platforms": platforms,
        "year_range": [int(min(years)), int(max(years))],
        "years_included": [int(year) for year in sorted(years)],
        "interactions_rows": int(len(interactions_df)),
        "posts_rows_for_gini": int(len(posts_df)),
        "pagerank_rows": int(len(pagerank_all_df)),
        "macro_rows": int(len(macro_df)),
        "gini_rows": int(len(gini_df)),
        "churn_rows": int(len(churn_df)),
    }
    (output_dir / "rq3_run_summary.json").write_text(
        json.dumps(summary_payload, indent=2),
        encoding="utf-8",
    )

    print(
        "[analyze_rq3_temporal] Complete. years={years} interactions={rows} output_dir={out}".format(
            years=f"{min(years)}-{max(years)}",
            rows=len(interactions_df),
            out=output_dir,
        )
    )


if __name__ == "__main__":
    main()
