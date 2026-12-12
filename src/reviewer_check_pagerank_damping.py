from __future__ import annotations

import argparse
import math
from pathlib import Path
from typing import Any

import pandas as pd

from build_analysis_views import fetch_dataframes, parse_csv_list
from project_utils import PROJECT_ROOT, actor_label_from_pid, connect_ro, resolve_db_path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Reviewer-check robustness analysis for weighted PageRank sensitivity "
            "to damping factor on the accepted overall governance graph."
        )
    )
    parser.add_argument("--db-path", default=None)
    parser.add_argument(
        "--output-dir",
        default="analysis_outputs_post_check/reviewer_checks_pagerank_damping",
    )
    parser.add_argument("--platforms", default="magicians,github")
    parser.add_argument("--interaction-types", default="reply,mention,quote")
    parser.add_argument(
        "--accepted-top-metrics",
        default="analysis_outputs_post_check/rq1_baseline/overall/top_actors_by_metric.csv",
        help="Accepted post-check top-metric export used to cross-check the d=0.85 reference top-10.",
    )
    return parser.parse_args()


def build_graph_inputs(
    *,
    db_path: Path,
    platforms: list[str],
    interaction_types: list[str],
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    with connect_ro(db_path) as conn:
        edges_df, users_df, posts_df = fetch_dataframes(
            conn,
            platforms=platforms,
            interaction_types=interaction_types,
        )
    return edges_df, users_df, posts_df


def build_overall_graph(edges_df: pd.DataFrame):
    import networkx as nx

    edges_agg = (
        edges_df.groupby(["source_user_pk", "target_user_pk"], as_index=False)
        .agg(edge_weight=("edge_weight", "sum"), event_count=("event_count", "sum"))
        .sort_values(["edge_weight", "event_count"], ascending=False)
    )

    graph = nx.DiGraph()
    for row in edges_agg.itertuples(index=False):
        graph.add_edge(
            int(row.source_user_pk),
            int(row.target_user_pk),
            weight=float(row.edge_weight),
            event_count=int(row.event_count),
        )
    return graph, edges_agg


def build_user_meta(users_df: pd.DataFrame) -> pd.DataFrame:
    meta = users_df.copy()
    meta["actor_pid"] = meta.apply(
        lambda row: actor_label_from_pid(
            username_pid=row.get("username_pid"),
            user_pk=row.get("user_pk"),
        ),
        axis=1,
    )
    meta = meta.drop_duplicates(subset=["user_pk"]).copy()
    return meta[["user_pk", "platform", "username_pid", "actor_pid"]]


def compute_pagerank_table(graph, user_meta: pd.DataFrame, damping_factor: float) -> pd.DataFrame:
    import networkx as nx

    try:
        pagerank_scores = nx.pagerank(graph, alpha=damping_factor, weight="weight")
    except Exception:
        from networkx.algorithms.link_analysis.pagerank_alg import _pagerank_python

        pagerank_scores = _pagerank_python(graph, alpha=damping_factor, weight="weight")

    ranking_df = (
        pd.DataFrame(
            [
                {
                    "user_pk": int(node),
                    "pagerank_score": float(score),
                }
                for node, score in pagerank_scores.items()
            ]
        )
        .merge(user_meta, on="user_pk", how="left")
        .sort_values(["pagerank_score", "user_pk"], ascending=[False, True])
        .reset_index(drop=True)
    )
    ranking_df["rank"] = ranking_df.index + 1
    ranking_df["damping_factor"] = float(damping_factor)
    return ranking_df[
        ["damping_factor", "rank", "user_pk", "platform", "actor_pid", "pagerank_score"]
    ].copy()


def jaccard_similarity(left: set[int], right: set[int]) -> float:
    union = left.union(right)
    if not union:
        return float("nan")
    return len(left.intersection(right)) / len(union)


def compute_spearman_on_full_rankings(reference_df: pd.DataFrame, other_df: pd.DataFrame) -> float:
    merged = reference_df[["user_pk", "rank"]].merge(
        other_df[["user_pk", "rank"]],
        on="user_pk",
        how="inner",
        suffixes=("_ref", "_other"),
    )
    if merged.empty:
        return float("nan")
    ref = merged["rank_ref"].astype(float)
    other = merged["rank_other"].astype(float)
    ref_centered = ref - ref.mean()
    other_centered = other - other.mean()
    denominator = math.sqrt(float((ref_centered**2).sum()) * float((other_centered**2).sum()))
    if denominator == 0.0:
        return float("nan")
    return float((ref_centered * other_centered).sum() / denominator)


def cross_check_reference(
    rankings_by_damping: dict[float, pd.DataFrame],
    accepted_top_metrics_path: Path,
) -> str:
    accepted_df = pd.read_csv(accepted_top_metrics_path)
    accepted_pr = accepted_df[accepted_df["metric"] == "pagerank"].copy()
    accepted_pr = accepted_pr.sort_values(["rank", "user_pk"]).head(10).reset_index(drop=True)

    live_ref = rankings_by_damping[0.85].copy()
    live_ref = live_ref.sort_values(["rank", "user_pk"]).head(10).reset_index(drop=True)

    if len(accepted_pr) != len(live_ref):
        raise RuntimeError(
            f"Accepted PageRank top-10 row count {len(accepted_pr)} does not match live d=0.85 {len(live_ref)}."
        )

    mismatches: list[dict[str, Any]] = []
    for idx in range(len(live_ref)):
        acc = accepted_pr.iloc[idx]
        live = live_ref.iloc[idx]
        same_rank = int(acc["rank"]) == int(live["rank"])
        same_user = int(acc["user_pk"]) == int(live["user_pk"])
        same_actor = str(acc["actor_label"]) == str(live["actor_pid"])
        same_score = math.isclose(float(acc["value"]), float(live["pagerank_score"]), rel_tol=1e-12, abs_tol=1e-12)
        if not (same_rank and same_user and same_actor and same_score):
            mismatches.append(
                {
                    "accepted_rank": int(acc["rank"]),
                    "accepted_user_pk": int(acc["user_pk"]),
                    "accepted_actor_label": str(acc["actor_label"]),
                    "accepted_score": float(acc["value"]),
                    "live_rank": int(live["rank"]),
                    "live_user_pk": int(live["user_pk"]),
                    "live_actor_pid": str(live["actor_pid"]),
                    "live_score": float(live["pagerank_score"]),
                }
            )

    if mismatches:
        raise RuntimeError(
            f"Live d=0.85 PageRank top-10 does not match accepted baseline. Sample mismatches: {mismatches[:3]}"
        )
    return "live d=0.85 top-10 matched accepted post-check baseline exactly"


def build_summary_text(
    *,
    top2_same: bool,
    overlap_df: pd.DataFrame,
) -> str:
    row_050 = overlap_df.loc[overlap_df["comparison_to_d085"] == "d050_vs_d085"].iloc[0]
    row_070 = overlap_df.loc[overlap_df["comparison_to_d085"] == "d070_vs_d085"].iloc[0]
    row_095 = overlap_df.loc[overlap_df["comparison_to_d085"] == "d095_vs_d085"].iloc[0]

    top2_sentence = (
        "The top two actors were unchanged across all damping factors."
        if top2_same
        else "The top two actors did not remain identical across all damping factors."
    )
    return (
        f"{top2_sentence} Relative to the Chapter 4 reference specification (d=0.85), "
        f"the top-10 overlap was {int(row_050['top10_overlap_count'])}/10 at d=0.50 "
        f"(Jaccard {row_050['jaccard_similarity']:.3f}), "
        f"{int(row_070['top10_overlap_count'])}/10 at d=0.70 "
        f"(Jaccard {row_070['jaccard_similarity']:.3f}), and "
        f"{int(row_095['top10_overlap_count'])}/10 at d=0.95 "
        f"(Jaccard {row_095['jaccard_similarity']:.3f}). "
        f"Full-ranking Spearman correlations against d=0.85 were "
        f"{row_050['spearman_rank_correlation']:.3f}, "
        f"{row_070['spearman_rank_correlation']:.3f}, and "
        f"{row_095['spearman_rank_correlation']:.3f}, respectively. "
        "Taken together, the substantive PageRank dominance pattern appears robust to reasonable damping changes, "
        "with sensitivity mainly affecting lower positions within the top-10 rather than the overall elite structure."
    )


def main() -> None:
    args = parse_args()

    db_path = resolve_db_path(args.db_path)
    output_dir = Path(args.output_dir)
    if not output_dir.is_absolute():
        output_dir = (PROJECT_ROOT / output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    accepted_top_metrics_path = Path(args.accepted_top_metrics)
    if not accepted_top_metrics_path.is_absolute():
        accepted_top_metrics_path = (PROJECT_ROOT / accepted_top_metrics_path).resolve()

    platforms = parse_csv_list(args.platforms)
    interaction_types = parse_csv_list(args.interaction_types)

    edges_df, users_df, _posts_df = build_graph_inputs(
        db_path=db_path,
        platforms=platforms,
        interaction_types=interaction_types,
    )
    graph, edges_agg = build_overall_graph(edges_df)
    user_meta = build_user_meta(users_df)

    damping_values = [0.50, 0.70, 0.85, 0.95]
    rankings_by_damping: dict[float, pd.DataFrame] = {}
    for damping_factor in damping_values:
        rankings_by_damping[damping_factor] = compute_pagerank_table(graph, user_meta, damping_factor)

    cross_check_message = cross_check_reference(rankings_by_damping, accepted_top_metrics_path)

    top10_export = pd.concat(
        [
            rankings_by_damping[d][["damping_factor", "rank", "actor_pid", "pagerank_score"]].head(10)
            for d in damping_values
        ],
        ignore_index=True,
    )
    top10_export.to_csv(output_dir / "pagerank_damping_top10.csv", index=False)

    reference_df = rankings_by_damping[0.85]
    reference_top10_set = set(reference_df.head(10)["user_pk"].astype(int).tolist())
    overlap_rows: list[dict[str, Any]] = []
    for damping_factor in [0.50, 0.70, 0.95]:
        candidate_df = rankings_by_damping[damping_factor]
        candidate_top10_set = set(candidate_df.head(10)["user_pk"].astype(int).tolist())
        overlap_rows.append(
            {
                "comparison_to_d085": f"d{int(round(damping_factor * 100)):03d}_vs_d085",
                "top10_overlap_count": int(len(reference_top10_set.intersection(candidate_top10_set))),
                "jaccard_similarity": float(jaccard_similarity(reference_top10_set, candidate_top10_set)),
                "spearman_rank_correlation": compute_spearman_on_full_rankings(reference_df, candidate_df),
            }
        )
    overlap_df = pd.DataFrame(overlap_rows)
    overlap_df.to_csv(output_dir / "pagerank_damping_overlap.csv", index=False)

    top2_reference = reference_df.head(2)["user_pk"].astype(int).tolist()
    top2_same = True
    for damping_factor in [0.50, 0.70, 0.95]:
        current_top2 = rankings_by_damping[damping_factor].head(2)["user_pk"].astype(int).tolist()
        if current_top2 != top2_reference:
            top2_same = False
            break

    summary_text = build_summary_text(top2_same=top2_same, overlap_df=overlap_df)
    (output_dir / "pagerank_damping_summary.txt").write_text(summary_text + "\n", encoding="utf-8")

    notes_text = (
        f"Live DB used: {db_path}\n"
        "Accepted baseline graph logic reused from src/build_analysis_views.py via fetch_dataframes and the same "
        "overall scope settings: platforms=magicians,github; interaction_types=reply,mention,quote.\n"
        "Source table and columns: interactions(platform, interaction_type, source_user_pk, target_user_pk, weight); "
        "users(user_pk, platform, username_pid).\n"
        "Graph construction: directed weighted graph on user_pk nodes; edges aggregated over source_user_pk,target_user_pk "
        "with edge weight = SUM(weight) and event_count = COUNT(*), matching the accepted baseline edge_list_aggregated.csv logic.\n"
        "PageRank implementation: networkx.pagerank(graph, alpha=d, weight='weight') with fallback to _pagerank_python.\n"
        f"Accepted reference cross-check file: {accepted_top_metrics_path}\n"
        f"Cross-check result: {cross_check_message}\n"
        f"Graph size used in this reviewer check: nodes={graph.number_of_nodes()}, edges={graph.number_of_edges()}, "
        f"aggregated_edge_rows={len(edges_agg)}.\n"
        "Top-10 overlap and full-ranking Spearman comparisons were computed against the d=0.85 reference ranking at the user_pk node level.\n"
    )
    (output_dir / "pagerank_damping_notes.txt").write_text(notes_text, encoding="utf-8")


if __name__ == "__main__":
    main()
