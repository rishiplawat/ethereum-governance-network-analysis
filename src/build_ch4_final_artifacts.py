from __future__ import annotations

import argparse
import json
import math
import sqlite3
from pathlib import Path
from typing import Any

import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import networkx as nx
import numpy as np
import pandas as pd

from project_utils import PROJECT_ROOT, resolve_db_path, utc_now_iso


RQ1_RQ2_ROOT = Path("analysis_outputs_post_check")
RQ3_ROOT = Path("analysis_outputs") / "RQ3"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build final Chapter 4 dissertation-ready tables and figures.")
    parser.add_argument("--db-path", default=None)
    parser.add_argument("--rq1-rq2-root", default=str(RQ1_RQ2_ROOT))
    parser.add_argument("--rq3-root", default=str(RQ3_ROOT))
    parser.add_argument("--output-root", default=str(RQ1_RQ2_ROOT))
    return parser.parse_args()


def load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def ensure_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def style_matplotlib() -> None:
    plt.rcParams.update(
        {
            "figure.figsize": (8.0, 5.0),
            "figure.dpi": 150,
            "savefig.dpi": 300,
            "font.family": "DejaVu Serif",
            "axes.titlesize": 12,
            "axes.labelsize": 11,
            "xtick.labelsize": 9,
            "ytick.labelsize": 9,
            "legend.fontsize": 9,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "axes.grid": True,
            "grid.alpha": 0.18,
            "grid.linewidth": 0.6,
        }
    )


def palette() -> dict[str, str]:
    return {
        "teal": "#406E6D",
        "slate": "#50637A",
        "clay": "#A65D57",
        "gold": "#B08A49",
        "olive": "#7A8A5B",
        "rose": "#92546A",
        "grey": "#6F7680",
        "light_grey": "#D8DDE3",
        "partial": "#EFE7D8",
        "github": "#A65D57",
        "magicians": "#406E6D",
    }


def save_figure(fig: plt.Figure, path: Path) -> None:
    fig.savefig(path, bbox_inches="tight", dpi=300)
    plt.close(fig)


def short_pid(pid: str, *, max_len: int = 14) -> str:
    if not isinstance(pid, str):
        return str(pid)
    if len(pid) <= max_len:
        return pid
    return pid[: max_len - 1] + "…"


def actor_display(pid: str | None, platform: str | None, *, short: bool = False) -> str:
    if pid is None or (isinstance(pid, float) and math.isnan(pid)):
        base = "unknown_pid"
    else:
        base = str(pid)
    base = short_pid(base, max_len=15) if short else base
    if platform:
        return f"{base} [{platform[0].upper()}]"
    return base


def lorenz_points(values: list[float]) -> tuple[list[float], list[float]]:
    clean = np.array([float(v) for v in values if float(v) >= 0.0], dtype=float)
    if clean.size == 0:
        return [0.0, 1.0], [0.0, 1.0]
    clean.sort()
    cumulative = np.cumsum(clean)
    total = float(cumulative[-1])
    if total <= 0.0:
        y = np.linspace(0.0, 1.0, clean.size + 1).tolist()
    else:
        y = [0.0] + (cumulative / total).tolist()
    x = np.linspace(0.0, 1.0, clean.size + 1).tolist()
    return x, y


def wilson_interval(successes: int, total: int, z: float = 1.959963984540054) -> tuple[float, float]:
    if total <= 0:
        return float("nan"), float("nan")
    phat = successes / total
    denom = 1.0 + (z**2 / total)
    center = (phat + (z**2 / (2 * total))) / denom
    margin = (z / denom) * math.sqrt((phat * (1 - phat) / total) + (z**2 / (4 * total**2)))
    return center - margin, center + margin


def fisher_exact_two_sided(a: int, b: int, c: int, d: int) -> float:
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
    return float(p_two_sided)


def compute_girvan_level1_modularity(edge_list_path: Path) -> float:
    edge_df = pd.read_csv(edge_list_path)
    graph = nx.DiGraph()
    for row in edge_df.itertuples(index=False):
        graph.add_edge(int(row.source_user_pk), int(row.target_user_pk), weight=float(row.edge_weight))
    undirected = graph.to_undirected()
    first_split = next(nx.community.girvan_newman(undirected))
    return float(nx.community.modularity(undirected, first_split, weight="weight"))


def build_tables(
    *,
    db_path: Path,
    rq1_rq2_root: Path,
    rq3_root: Path,
    tables_dir: Path,
) -> dict[str, pd.DataFrame]:
    overall_dir = rq1_rq2_root / "rq1_baseline" / "overall"
    rq2_dir = rq1_rq2_root / "rq2_network_structure"
    nak_dir = rq1_rq2_root / "nakamoto_cohort_influence"
    audit_dir = rq1_rq2_root

    summary = load_json(overall_dir / "summary.json")
    interaction_df = pd.read_csv(overall_dir / "interaction_type_counts.csv")
    inequality_df = pd.read_csv(overall_dir / "inequality_metrics.csv")
    actor_df = pd.read_csv(overall_dir / "actor_metrics.csv")
    top_metrics_df = pd.read_csv(overall_dir / "top_actors_by_metric.csv")
    communities_df = pd.read_csv(overall_dir / "louvain_communities.csv").sort_values("member_count", ascending=False)

    nak_summary = load_json(nak_dir / "nakamoto_cohort_run_summary.json")
    nak_outcome = pd.read_csv(nak_dir / "proposal_outcome_comparison.csv")
    overlap_diag = load_json(audit_dir / "authorship_discussion_overlap_diagnostics.json")
    domain_jaccard = pd.read_csv(rq2_dir / "domain_jaccard_similarity.csv")

    coverage_df = pd.read_csv(audit_dir / "proposal_coverage_by_year.csv")
    macro_df = pd.read_csv(rq3_root / "macro_metrics_yearly.csv")
    gini_yearly_df = pd.read_csv(rq3_root / "inequality_yearly_gini.csv")
    churn_df = pd.read_csv(rq3_root / "elite_churn_yearly.csv")
    time_df = pd.read_csv(rq3_root / "time_to_resolution_yearly.csv")
    spikes_df = pd.read_csv(rq3_root / "interaction_spikes.csv")

    girvan_modularity = compute_girvan_level1_modularity(overall_dir / "edge_list_aggregated.csv")

    interaction_total = int(interaction_df["event_count"].sum())
    table_a = pd.DataFrame(
        [
            {
                "total_actors": int(summary["nodes"]),
                "total_edges": int(summary["edges"]),
                "density": round(float(summary["density_directed"]), 6),
                "louvain_community_count": int(summary["louvain_community_count"]),
                "louvain_modularity": round(float(summary["louvain_modularity"]), 3),
                "girvan_newman_level1_modularity": round(float(girvan_modularity), 3),
                "temporal_note": "2026 is partial in temporal outputs",
            }
        ]
    )

    table_b = interaction_df.copy()
    table_b["interaction_share_pct"] = (table_b["event_count"] / interaction_total * 100.0).round(1)
    table_b = table_b.rename(columns={"interaction_type": "interaction_type", "event_count": "interaction_count"})
    table_b = table_b[["interaction_type", "interaction_count", "interaction_share_pct"]]

    inequality_map = dict(zip(inequality_df["metric"], inequality_df["value"]))
    table_c = pd.DataFrame(
        [
            {
                "gini_posts": round(float(inequality_map["gini_posts_count"]), 3),
                "gini_outgoing_interactions": round(float(inequality_map["gini_out_strength"]), 3),
                "entropy_posts": round(float(inequality_map["entropy_posts_count"]), 3),
                "normalised_entropy_posts": round(float(inequality_map["entropy_posts_count_normalized"]), 3),
                "nakamoto_coefficient_posts_51pct": int(round(float(inequality_map["nakamoto_posts_count_51pct"]))),
                "total_network_actors": int(summary["nodes"]),
                "users_with_posts_in_cohort_universe": int(nak_summary["total_users_with_posts"]),
                "elite_cohort_size_51pct_posts": int(nak_summary["cohort_size"]),
            }
        ]
    )

    metric_name_map = {
        "pagerank": "PageRank",
        "betweenness": "Betweenness",
        "eigenvector_undirected": "Eigenvector centrality",
        "core_number": "k-core",
    }
    table_d = top_metrics_df[top_metrics_df["metric"].isin(metric_name_map.keys())].copy()
    table_d["metric"] = table_d["metric"].map(metric_name_map)
    table_d = table_d[table_d["rank"] <= 10].copy()
    table_d["score"] = table_d["value"].astype(float)
    table_d = table_d.merge(actor_df[["user_pk", "platform"]], on="user_pk", how="left")
    table_d = table_d[["metric", "rank", "user_pk", "platform", "actor_label", "score"]]

    top10_communities = communities_df.head(10).copy()
    total_actors = int(summary["nodes"])
    top10_communities["community_share_pct"] = (top10_communities["member_count"] / total_actors * 100.0).round(2)
    top10_communities.insert(0, "total_communities", int(summary["louvain_community_count"]))
    top10_communities.insert(1, "community_rank", range(1, len(top10_communities) + 1))
    table_e = top10_communities.rename(columns={"member_count": "community_size"})[
        ["total_communities", "community_rank", "community_size", "community_share_pct"]
    ]

    class_order = [
        "elite_authored",
        "long_tail_authored",
        "long_tail_authored_elite_sponsored",
        "unmapped_authorship",
    ]
    class_label_map = {
        "elite_authored": "Elite-authored",
        "long_tail_authored": "Long-tail-authored",
        "long_tail_authored_elite_sponsored": "Long-tail-authored, elite-sponsored",
        "unmapped_authorship": "Unmapped authorship",
    }
    table_f = nak_outcome.copy()
    table_f["class"] = table_f["proposal_class"].map(class_label_map)
    wilson_low = []
    wilson_high = []
    comparison = []
    p_values = []
    long_tail_row = table_f.loc[table_f["proposal_class"] == "long_tail_authored"].iloc[0]
    for row in table_f.itertuples(index=False):
        low, high = wilson_interval(int(row.accepted_count), int(row.labeled_outcomes))
        wilson_low.append(low * 100.0 if not math.isnan(low) else float("nan"))
        wilson_high.append(high * 100.0 if not math.isnan(high) else float("nan"))
        if row.proposal_class == "elite_authored":
            comparison.append("vs Long-tail-authored")
            p_values.append(
                fisher_exact_two_sided(
                    int(row.accepted_count),
                    int(row.rejected_count),
                    int(long_tail_row.accepted_count),
                    int(long_tail_row.rejected_count),
                )
            )
        elif row.proposal_class == "long_tail_authored_elite_sponsored":
            comparison.append("vs Long-tail-authored")
            p_values.append(
                fisher_exact_two_sided(
                    int(row.accepted_count),
                    int(row.rejected_count),
                    int(long_tail_row.accepted_count),
                    int(long_tail_row.rejected_count),
                )
            )
        else:
            comparison.append("")
            p_values.append(float("nan"))
    table_f["accepted"] = table_f["accepted_count"].astype(int)
    table_f["rejected"] = table_f["rejected_count"].astype(int)
    table_f["labelled_outcomes"] = table_f["labeled_outcomes"].astype(int)
    table_f["acceptance_rate_pct"] = (table_f["acceptance_rate"] * 100.0).round(1)
    table_f["wilson_95_low_pct"] = [round(v, 1) if not math.isnan(v) else np.nan for v in wilson_low]
    table_f["wilson_95_high_pct"] = [round(v, 1) if not math.isnan(v) else np.nan for v in wilson_high]
    table_f["comparison"] = comparison
    table_f["fisher_exact_p_value"] = [round(v, 4) if not math.isnan(v) else np.nan for v in p_values]
    table_f = table_f.set_index("proposal_class").loc[class_order].reset_index(drop=False)
    table_f = table_f[[
        "class",
        "accepted",
        "rejected",
        "labelled_outcomes",
        "acceptance_rate_pct",
        "wilson_95_low_pct",
        "wilson_95_high_pct",
        "comparison",
        "fisher_exact_p_value",
    ]]

    g_rows = []
    for row in domain_jaccard.itertuples(index=False):
        g_rows.append(
            {
                "section": "Domain overlap",
                "metric": f"{row.domain_left} vs {row.domain_right} Jaccard",
                "value": round(float(row.jaccard_similarity), 3),
            }
        )
    g_rows.extend(
        [
            {"section": "Role overlap", "metric": "Top-N authors", "value": int(overlap_diag["top_author_pids"])},
            {
                "section": "Role overlap",
                "metric": "Top-N discussion actors",
                "value": int(overlap_diag["top_discussion_pids"]),
            },
            {"section": "Role overlap", "metric": "Intersection size", "value": int(overlap_diag["intersection_size"])},
            {
                "section": "Role overlap",
                "metric": "Overlap share of top authors",
                "value": round(
                    float(overlap_diag["intersection_size"]) / max(1, int(overlap_diag["top_author_pids"])),
                    3,
                ),
            },
            {
                "section": "Role overlap",
                "metric": "Overlap share of top discussion actors",
                "value": round(
                    float(overlap_diag["intersection_size"]) / max(1, int(overlap_diag["top_discussion_pids"])),
                    3,
                ),
            },
            {
                "section": "Role overlap",
                "metric": "Top author PIDs present in users",
                "value": int(overlap_diag["top_author_pids_present_in_users"]),
            },
            {
                "section": "Role overlap",
                "metric": "Top author PIDs present in posts",
                "value": int(overlap_diag["top_author_pids_present_in_posts"]),
            },
            {
                "section": "Role overlap",
                "metric": "Top author PIDs with exact same-PID identity link",
                "value": int(overlap_diag["top_author_pids_with_exact_same_pid_identity_link"]),
            },
        ]
    )
    table_g = pd.DataFrame(g_rows)

    churn_yearly = churn_df.rename(
        columns={
            "year_to": "year",
            "retention_rate": "retention_from_previous_year",
            "churn_rate": "churn_from_previous_year",
        }
    )[["year", "retention_from_previous_year", "churn_from_previous_year"]]
    time_yearly = time_df.rename(
        columns={
            "year_bucket": "year",
            "proposal_count": "governance_speed_n",
            "average_time_to_resolution_days": "mean_time_to_resolution_days",
            "median_time_to_resolution_days": "median_time_to_resolution_days",
        }
    )[["year", "governance_speed_n", "mean_time_to_resolution_days", "median_time_to_resolution_days"]]
    partial_flags = coverage_df.rename(columns={"partial_year": "partial_year_flag"})[["year", "partial_year_flag"]]
    table_h = (
        macro_df.rename(
            columns={
                "number_of_nodes": "nodes",
                "number_of_unique_edges": "unique_edges",
                "total_interaction_weight": "total_interaction_weight",
                "network_density": "density",
            }
        )[["year", "nodes", "unique_edges", "total_interaction_weight", "density"]]
        .merge(
            gini_yearly_df.rename(
                columns={
                    "gini_posts": "gini_posts",
                    "gini_outgoing_interactions": "gini_outgoing_interactions",
                }
            )[["year", "gini_posts", "gini_outgoing_interactions"]],
            on="year",
            how="left",
        )
        .merge(churn_yearly, on="year", how="left")
        .merge(time_yearly, on="year", how="left")
        .merge(partial_flags, on="year", how="left")
    )
    table_h["partial_year_flag"] = table_h["partial_year_flag"].fillna(False)
    table_h = table_h.round(
        {
            "density": 6,
            "gini_posts": 3,
            "gini_outgoing_interactions": 3,
            "retention_from_previous_year": 3,
            "churn_from_previous_year": 3,
            "mean_time_to_resolution_days": 1,
            "median_time_to_resolution_days": 1,
        }
    )

    table_i = spikes_df[["week_start", "interaction_volume", "z_score"]].copy()
    table_i = table_i.rename(columns={"week_start": "week"})
    table_i["event_annotation"] = ""
    table_i["z_score"] = table_i["z_score"].round(3)

    def format_overlap_value(value: Any) -> str:
        numeric = float(value)
        if numeric.is_integer():
            return str(int(numeric))
        return f"{numeric:.3f}"

    table_g["value"] = table_g["value"].map(format_overlap_value)

    tables = {
        "table_a_analytical_scope.csv": table_a,
        "table_b_interaction_composition.csv": table_b,
        "table_c_inequality_metrics.csv": table_c,
        "table_d_top_actors_by_metric.csv": table_d,
        "table_e_community_structure.csv": table_e,
        "table_f_cohort_outcomes.csv": table_f,
        "table_g_domain_and_role_overlap.csv": table_g,
        "table_h_temporal_summary.csv": table_h,
        "table_i_burstiness_spikes.csv": table_i,
    }
    for name, frame in tables.items():
        frame.to_csv(tables_dir / name, index=False)
    return tables


def build_figures(
    *,
    db_path: Path,
    rq1_rq2_root: Path,
    rq3_root: Path,
    figures_dir: Path,
    tables: dict[str, pd.DataFrame],
) -> pd.DataFrame:
    colors = palette()
    overall_dir = rq1_rq2_root / "rq1_baseline" / "overall"
    rq2_dir = rq1_rq2_root / "rq2_network_structure"
    bikeshed_dir = rq1_rq2_root / "bikeshedding_effect"
    nak_dir = rq1_rq2_root / "nakamoto_cohort_influence"

    actor_df = pd.read_csv(overall_dir / "actor_metrics.csv")
    communities_df = pd.read_csv(overall_dir / "louvain_communities.csv").sort_values("member_count", ascending=False)
    domain_jaccard = pd.read_csv(rq2_dir / "domain_jaccard_similarity.csv")
    weekly_df = pd.read_csv(rq3_root / "weekly_interaction_volume.csv")
    spikes_df = pd.read_csv(rq3_root / "interaction_spikes.csv")
    bikeshed_df = pd.read_csv(bikeshed_dir / "bikeshedding_proposal_metrics.csv")
    bureau_top10 = pd.read_csv(rq3_root / "bureaucratisation_yearly_top10_pagerank.csv")
    churn_df = pd.read_csv(rq3_root / "elite_churn_yearly.csv")
    summary = load_json(overall_dir / "summary.json")

    with sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True) as conn:
        user_map = pd.read_sql_query(
            """
            SELECT user_pk, platform, username_pid
            FROM users
            WHERE username_pid IS NOT NULL
              AND TRIM(username_pid) <> ''
            """,
            conn,
        )
    user_lookup = user_map.set_index("user_pk").to_dict(orient="index")

    manifest_rows: list[dict[str, str]] = []

    # Lorenz curve
    posts_values = actor_df["posts_count"].fillna(0).astype(float).tolist()
    x_vals, y_vals = lorenz_points(posts_values)
    gini_posts = float(tables["table_c_inequality_metrics.csv"]["gini_posts"].iloc[0])
    fig, ax = plt.subplots(figsize=(6.8, 5.4))
    ax.plot(x_vals, y_vals, color=colors["teal"], linewidth=2.2, label="Observed")
    ax.plot([0, 1], [0, 1], color=colors["grey"], linestyle="--", linewidth=1.2, label="Equality line")
    ax.set_xlabel("Cumulative share of actors")
    ax.set_ylabel("Cumulative share of posts")
    ax.set_title("Lorenz Curve of Participation")
    ax.legend(frameon=False, loc="upper left")
    ax.text(0.60, 0.18, f"Gini = {gini_posts:.3f}", transform=ax.transAxes, fontsize=10)
    lorenz_name = "fig_rq1_lorenz_curve_posts.png"
    save_figure(fig, figures_dir / lorenz_name)
    manifest_rows.append(
        {
            "filename": lorenz_name,
            "subsection": "RQ1 inequality and decentralisation",
            "placement": "main chapter",
            "reason": "Core visual for concentration in participation; strong and easy to interpret.",
        }
    )

    # Interaction composition
    table_b = tables["table_b_interaction_composition.csv"].copy()
    fig, ax = plt.subplots(figsize=(7.2, 4.6))
    order = ["reply", "mention", "quote"]
    table_b["interaction_type"] = pd.Categorical(table_b["interaction_type"], categories=order, ordered=True)
    table_b = table_b.sort_values("interaction_type")
    bar_colors = [colors["teal"], colors["slate"], colors["clay"]]
    ax.barh(table_b["interaction_type"].str.title(), table_b["interaction_count"], color=bar_colors)
    ax.set_xlabel("Interaction events")
    ax.set_title("Interaction Composition")
    for idx, row in enumerate(table_b.itertuples(index=False)):
        ax.text(row.interaction_count + 80, idx, f"{row.interaction_share_pct:.1f}%", va="center", fontsize=9)
    interaction_name = "fig_rq1_interaction_type_composition.png"
    save_figure(fig, figures_dir / interaction_name)
    manifest_rows.append(
        {
            "filename": interaction_name,
            "subsection": "RQ1 interaction composition",
            "placement": "main chapter",
            "reason": "Directly summarises whether replies, mentions, or quotes dominate the interaction mix.",
        }
    )

    # Top PageRank actors
    table_d = tables["table_d_top_actors_by_metric.csv"].copy()
    pr_top = table_d[table_d["metric"] == "PageRank"].head(10).copy().sort_values("score")
    fig, ax = plt.subplots(figsize=(7.8, 5.2))
    pr_colors = [colors.get(platform, colors["grey"]) for platform in pr_top["platform"]]
    ax.hlines(pr_top["actor_label"], xmin=0.0, xmax=pr_top["score"], color=pr_colors, linewidth=2)
    ax.scatter(pr_top["score"], pr_top["actor_label"], color=pr_colors, s=42, zorder=3)
    ax.set_xlabel("PageRank score")
    ax.set_title("Top 10 Actors by PageRank")
    top_pagerank_name = "fig_rq2_top10_pagerank_lollipop.png"
    save_figure(fig, figures_dir / top_pagerank_name)
    manifest_rows.append(
        {
            "filename": top_pagerank_name,
            "subsection": "RQ2 concentrated influence",
            "placement": "main chapter",
            "reason": "Shows the elite concentration pattern directly with PID-only labels.",
        }
    )

    # Community sizes
    top15 = communities_df.head(15).copy()
    total_actors = int(summary["nodes"])
    top15["share_pct"] = top15["member_count"] / total_actors * 100.0
    fig, ax = plt.subplots(figsize=(7.8, 5.4))
    labels = [f"C{int(row.community_id)}" for row in top15.itertuples(index=False)]
    ax.barh(labels[::-1], top15["share_pct"].iloc[::-1], color=colors["slate"])
    ax.set_xlabel("Share of actors (%)")
    ax.set_title("Largest Louvain Communities")
    community_name = "fig_rq2_louvain_community_sizes_ranked.png"
    save_figure(fig, figures_dir / community_name)
    manifest_rows.append(
        {
            "filename": community_name,
            "subsection": "RQ2 community structure",
            "placement": "main chapter",
            "reason": "The community-size skew is a strong structural finding worth showing in the main text.",
        }
    )

    # Domain Jaccard heatmap
    heat_domains = ["Core", "ERC", "Meta"]
    heat = np.ones((3, 3), dtype=float)
    for row in domain_jaccard.itertuples(index=False):
        i = heat_domains.index(row.domain_left)
        j = heat_domains.index(row.domain_right)
        heat[i, j] = float(row.jaccard_similarity)
        heat[j, i] = float(row.jaccard_similarity)
    fig, ax = plt.subplots(figsize=(5.6, 5.0))
    im = ax.imshow(heat, vmin=0.0, vmax=1.0, cmap="Blues")
    ax.set_xticks(range(3), heat_domains)
    ax.set_yticks(range(3), heat_domains)
    for i in range(3):
        for j in range(3):
            ax.text(j, i, f"{heat[i, j]:.2f}", ha="center", va="center", color="black", fontsize=10)
    fig.colorbar(im, ax=ax, fraction=0.046, pad=0.04, label="Jaccard similarity")
    ax.set_title("Cross-domain Top-actor Overlap")
    domain_heatmap_name = "fig_rq2_domain_jaccard_heatmap.png"
    save_figure(fig, figures_dir / domain_heatmap_name)
    manifest_rows.append(
        {
            "filename": domain_heatmap_name,
            "subsection": "RQ2 domain overlap",
            "placement": "appendix",
            "reason": "Useful comparative detail, but secondary relative to the main centrality and community results.",
        }
    )

    # Acceptance CI
    table_f = tables["table_f_cohort_outcomes.csv"].copy()
    plot_f = table_f[table_f["class"] != "Unmapped authorship"].copy()
    plot_f = plot_f.iloc[::-1].reset_index(drop=True)
    mid = plot_f["acceptance_rate_pct"].astype(float).to_numpy()
    low = plot_f["wilson_95_low_pct"].astype(float).to_numpy()
    high = plot_f["wilson_95_high_pct"].astype(float).to_numpy()
    fig, ax = plt.subplots(figsize=(8.0, 4.8))
    y = np.arange(len(plot_f))
    ax.errorbar(
        mid,
        y,
        xerr=np.vstack([mid - low, high - mid]),
        fmt="o",
        color=colors["clay"],
        ecolor=colors["grey"],
        capsize=4,
        linewidth=1.5,
        markersize=6,
    )
    ax.set_yticks(y, plot_f["class"])
    ax.set_xlabel("Acceptance rate (%)")
    ax.set_title("Proposal Acceptance by Cohort Class")
    for idx, row in enumerate(plot_f.itertuples(index=False)):
        ax.text(high[idx] + 1.5, idx, f"n={int(row.labelled_outcomes)}", va="center", fontsize=9)
    accept_name = "fig_rq2_acceptance_rate_wilson_ci.png"
    save_figure(fig, figures_dir / accept_name)
    manifest_rows.append(
        {
            "filename": accept_name,
            "subsection": "RQ2 cohort influence",
            "placement": "appendix",
            "reason": "The comparison is descriptive and not statistically strong under the cleaned exact-PID pipeline.",
        }
    )

    # Proposal count by class
    class_counts = pd.read_csv(nak_dir / "proposal_outcome_comparison.csv")
    class_counts["class"] = class_counts["proposal_class"].map(
        {
            "elite_authored": "Elite-authored",
            "long_tail_authored": "Long-tail-authored",
            "long_tail_authored_elite_sponsored": "Long-tail-authored, elite-sponsored",
            "unmapped_authorship": "Unmapped authorship",
        }
    )
    class_counts = class_counts.iloc[::-1].copy()
    fig, ax = plt.subplots(figsize=(8.2, 5.2))
    ax.barh(class_counts["class"], class_counts["total_proposals"], color=colors["olive"])
    ax.set_xlabel("Proposal count")
    ax.set_title("Proposal Counts by Cohort Class")
    count_name = "fig_rq2_proposal_count_by_class.png"
    save_figure(fig, figures_dir / count_name)
    manifest_rows.append(
        {
            "filename": count_name,
            "subsection": "RQ2 cohort influence",
            "placement": "appendix",
            "reason": "Best used alongside the cohort outcome table rather than as a main-text result figure.",
        }
    )

    # Inequality over time
    table_h = tables["table_h_temporal_summary.csv"].copy()
    fig, ax = plt.subplots(figsize=(8.2, 4.8))
    ax.plot(table_h["year"], table_h["gini_posts"], marker="o", color=colors["teal"], label="Posts")
    ax.plot(
        table_h["year"],
        table_h["gini_outgoing_interactions"],
        marker="o",
        color=colors["clay"],
        label="Outgoing interactions",
    )
    ax.axvspan(2025.5, 2026.5, color=colors["partial"], alpha=0.7)
    ax.text(2026, ax.get_ylim()[1] - 0.01, "2026 partial", ha="center", va="top", fontsize=9)
    ax.set_xlabel("Year")
    ax.set_ylabel("Gini coefficient")
    ax.set_title("Inequality Over Time")
    ax.legend(frameon=False, loc="best")
    inequality_name = "fig_rq3_inequality_over_time.png"
    save_figure(fig, figures_dir / inequality_name)
    manifest_rows.append(
        {
            "filename": inequality_name,
            "subsection": "RQ3 inequality over time",
            "placement": "main chapter",
            "reason": "This is a direct temporal answer to whether concentration changed over time.",
        }
    )

    # Macro metrics over time
    fig, axes = plt.subplots(2, 2, figsize=(9.2, 6.6), sharex=True)
    ax_list = axes.ravel()
    metrics = [
        ("nodes", "Nodes", colors["teal"]),
        ("unique_edges", "Unique edges", colors["slate"]),
        ("total_interaction_weight", "Total interaction weight", colors["clay"]),
        ("density", "Density", colors["olive"]),
    ]
    for ax, (column, title, color) in zip(ax_list, metrics):
        ax.plot(table_h["year"], table_h[column], marker="o", color=color, linewidth=2)
        ax.axvspan(2025.5, 2026.5, color=colors["partial"], alpha=0.7)
        ax.set_title(title)
        ax.set_xlabel("Year")
    ax_list[0].set_ylabel("Count")
    ax_list[1].set_ylabel("Count")
    ax_list[2].set_ylabel("Weight")
    ax_list[3].set_ylabel("Density")
    fig.suptitle("Macro Network Metrics Over Time", y=1.01, fontsize=13)
    fig.tight_layout()
    macro_name = "fig_rq3_macro_metrics_over_time.png"
    save_figure(fig, figures_dir / macro_name)
    manifest_rows.append(
        {
            "filename": macro_name,
            "subsection": "RQ3 macro network evolution",
            "placement": "main chapter",
            "reason": "Summarises network growth and changing structural scale in one clean figure.",
        }
    )

    # Time-to-resolution trend with sample sizes
    time_plot = pd.read_csv(rq3_root / "time_to_resolution_yearly.csv")
    fig, (ax1, ax2) = plt.subplots(
        2,
        1,
        figsize=(8.2, 6.0),
        sharex=True,
        gridspec_kw={"height_ratios": [3, 1], "hspace": 0.08},
    )
    ax1.plot(
        time_plot["year_bucket"],
        time_plot["average_time_to_resolution_days"],
        marker="o",
        color=colors["clay"],
        label="Mean",
    )
    ax1.plot(
        time_plot["year_bucket"],
        time_plot["median_time_to_resolution_days"],
        marker="o",
        color=colors["teal"],
        label="Median",
    )
    ax1.set_ylabel("Days")
    ax1.set_title("Governance Speed Over Time")
    ax1.legend(frameon=False)
    ax2.bar(time_plot["year_bucket"], time_plot["proposal_count"], color=colors["light_grey"])
    ax2.set_ylabel("n")
    ax2.set_xlabel("Year")
    time_name = "fig_rq3_time_to_resolution_trend.png"
    save_figure(fig, figures_dir / time_name)
    manifest_rows.append(
        {
            "filename": time_name,
            "subsection": "RQ3 governance speed",
            "placement": "main chapter",
            "reason": "Mean and median resolution times are central to the governance-speed claim.",
        }
    )

    # Burstiness time series
    weekly_df["week_start"] = pd.to_datetime(weekly_df["week_start"], utc=True)
    spikes_df["week_start"] = pd.to_datetime(spikes_df["week_start"], utc=True)
    fig, ax = plt.subplots(figsize=(9.0, 4.8))
    ax.plot(weekly_df["week_start"], weekly_df["interaction_volume"], color=colors["slate"], linewidth=1.4)
    ax.scatter(
        spikes_df["week_start"],
        spikes_df["interaction_volume"],
        color=colors["clay"],
        s=22,
        zorder=3,
        label="Spike weeks",
    )
    partial_start = pd.Timestamp("2026-01-01", tz="UTC")
    ax.axvspan(partial_start, weekly_df["week_start"].max(), color=colors["partial"], alpha=0.7)
    ax.set_title("Weekly Interaction Volume and Spike Weeks")
    ax.set_xlabel("Week")
    ax.set_ylabel("Interaction volume")
    ax.legend(frameon=False, loc="upper left")
    ax.xaxis.set_major_locator(mdates.YearLocator())
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
    burst_name = "fig_rq3_burstiness_time_series.png"
    save_figure(fig, figures_dir / burst_name)
    manifest_rows.append(
        {
            "filename": burst_name,
            "subsection": "RQ3 burstiness",
            "placement": "appendix",
            "reason": "Useful for temporal diagnostics, but event interpretation is secondary and 2026 is partial.",
        }
    )

    # Elite churn split figure
    churn_plot = churn_df.copy()
    churn_plot["transition_label"] = churn_plot["year_from"].astype(str) + "-" + churn_plot["year_to"].astype(str).str[-2:]
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(10.0, 4.5), gridspec_kw={"wspace": 0.22})
    ax1.plot(churn_plot["transition_label"], churn_plot["retention_rate"], marker="o", color=colors["teal"], label="Retention")
    ax1.plot(churn_plot["transition_label"], churn_plot["churn_rate"], marker="o", color=colors["clay"], label="Churn")
    ax1.set_ylim(0, 1)
    ax1.set_ylabel("Rate")
    ax1.set_title("Elite Retention and Churn")
    ax1.tick_params(axis="x", rotation=45)
    ax1.legend(frameon=False)
    ax2.plot(churn_plot["transition_label"], churn_plot["rank_spearman"], marker="o", color=colors["slate"])
    ax2.axhline(0, color=colors["grey"], linestyle="--", linewidth=1)
    ax2.set_ylabel("Spearman rank correlation")
    ax2.set_title("Rank Stability")
    ax2.tick_params(axis="x", rotation=45)
    elite_name = "fig_rq3_elite_churn_split.png"
    save_figure(fig, figures_dir / elite_name)
    manifest_rows.append(
        {
            "filename": elite_name,
            "subsection": "RQ3 elite churn",
            "placement": "main chapter",
            "reason": "The split view shows both turnover and stability without overloading a single panel.",
        }
    )

    # Bikeshedding faceted figure
    group_order = ["Core", "ERC", "Meta", "Other"]
    fig, axes = plt.subplots(2, 2, figsize=(9.5, 7.2), sharex=True, sharey=False)
    axes = axes.ravel()
    for ax, group in zip(axes, group_order):
        subset = bikeshed_df[bikeshed_df["proposal_group"] == group].copy()
        if len(subset) >= 80:
            hb = ax.hexbin(
                subset["complexity_score"],
                subset["total_posts"],
                gridsize=20,
                cmap="Greys",
                mincnt=1,
            )
        else:
            ax.scatter(
                subset["complexity_score"],
                subset["total_posts"],
                color=colors["slate"],
                alpha=0.6,
                s=18,
            )
        ranked_x = subset["complexity_score"].rank(method="average")
        ranked_y = subset["total_posts"].rank(method="average")
        rho = float(ranked_x.corr(ranked_y, method="pearson")) if len(subset) >= 3 else float("nan")
        ax.set_yscale("log")
        ax.set_title(f"{group} (n={len(subset)})")
        ax.text(0.03, 0.95, f"Spearman ρ = {rho:.2f}", transform=ax.transAxes, ha="left", va="top", fontsize=9)
    for ax in axes[2:]:
        ax.set_xlabel("Complexity score")
    axes[0].set_ylabel("Total posts")
    axes[2].set_ylabel("Total posts")
    fig.suptitle("Bikeshedding Test by Proposal Group", y=1.01, fontsize=13)
    fig.tight_layout()
    bikeshed_name = "fig_rq1_bikeshedding_faceted.png"
    save_figure(fig, figures_dir / bikeshed_name)
    manifest_rows.append(
        {
            "filename": bikeshed_name,
            "subsection": "RQ1 bikeshedding / Parkinson's Law of Triviality",
            "placement": "appendix",
            "reason": "The result is weak and best presented as a transparent null/near-null supplementary figure.",
        }
    )

    # Bureaucratisation / top-actor temporal heatmaps
    bureau_plot = bureau_top10.copy()
    bureau_plot["user_pk"] = bureau_plot["user_pk"].astype(int)
    bureau_plot["year"] = bureau_plot["year"].astype(int)
    bureau_plot["username_pid"] = bureau_plot["user_pk"].map(
        lambda user_pk: (user_lookup.get(int(user_pk), {}) or {}).get("username_pid")
    )
    bureau_plot["platform_clean"] = bureau_plot["user_pk"].map(
        lambda user_pk: (user_lookup.get(int(user_pk), {}) or {}).get("platform")
    )
    bureau_plot["display_short"] = bureau_plot.apply(
        lambda row: actor_display(row.username_pid, row.platform_clean, short=True),
        axis=1,
    )
    actor_stats = (
        bureau_plot.groupby(["display_short"], as_index=False)
        .agg(appearances=("year", "count"), mean_rank=("rank", "mean"))
        .sort_values(["appearances", "mean_rank", "display_short"], ascending=[False, True, True])
    )
    top_main_actors = actor_stats.head(8)["display_short"].tolist()
    all_actors = actor_stats["display_short"].tolist()

    def bureau_heatmap(actor_labels: list[str], *, filename: str, title: str, placement: str, reason: str) -> None:
        pivot = (
            bureau_plot[bureau_plot["display_short"].isin(actor_labels)]
            .pivot_table(index="display_short", columns="year", values="pagerank_score", aggfunc="max")
            .reindex(actor_labels)
        )
        fig_height = max(4.6, 0.34 * len(actor_labels) + 1.8)
        fig, ax = plt.subplots(figsize=(9.2, fig_height))
        masked = np.ma.masked_invalid(pivot.to_numpy(dtype=float))
        im = ax.imshow(masked, aspect="auto", cmap="Blues")
        ax.set_yticks(range(len(actor_labels)), actor_labels)
        ax.set_xticks(range(len(pivot.columns)), [str(year) for year in pivot.columns])
        if 2026 in pivot.columns:
            x_idx = list(pivot.columns).index(2026)
            ax.axvspan(x_idx - 0.5, x_idx + 0.5, color=colors["partial"], alpha=0.35)
        ax.set_title(title)
        fig.colorbar(im, ax=ax, fraction=0.035, pad=0.02, label="PageRank")
        save_figure(fig, figures_dir / filename)
        manifest_rows.append(
            {
                "filename": filename,
                "subsection": "RQ3 bureaucratisation / top-actor persistence",
                "placement": placement,
                "reason": reason,
            }
        )

    bureau_heatmap(
        top_main_actors,
        filename="fig_rq3_bureaucratisation_main.png",
        title="Most Recurring Top Actors Over Time",
        placement="main chapter",
        reason="A simplified heatmap shows recurring elite visibility without overwhelming the main text.",
    )
    bureau_heatmap(
        all_actors,
        filename="fig_rq3_bureaucratisation_appendix.png",
        title="All Actors Appearing in a Yearly Top-10 PageRank List",
        placement="appendix",
        reason="The full actor set is useful reference material but too dense for the main chapter.",
    )

    manifest_df = pd.DataFrame(manifest_rows)
    manifest_df.to_csv(figures_dir / "figure_manifest.csv", index=False)
    return manifest_df


def main() -> None:
    args = parse_args()
    style_matplotlib()

    db_path = resolve_db_path(args.db_path)
    rq1_rq2_root = Path(args.rq1_rq2_root)
    if not rq1_rq2_root.is_absolute():
        rq1_rq2_root = (PROJECT_ROOT / rq1_rq2_root).resolve()
    rq3_root = Path(args.rq3_root)
    if not rq3_root.is_absolute():
        rq3_root = (PROJECT_ROOT / rq3_root).resolve()
    output_root = Path(args.output_root)
    if not output_root.is_absolute():
        output_root = (PROJECT_ROOT / output_root).resolve()

    figures_dir = ensure_dir(output_root / "figures_final")
    tables_dir = ensure_dir(output_root / "tables_final")

    tables = build_tables(db_path=db_path, rq1_rq2_root=rq1_rq2_root, rq3_root=rq3_root, tables_dir=tables_dir)
    figure_manifest = build_figures(
        db_path=db_path,
        rq1_rq2_root=rq1_rq2_root,
        rq3_root=rq3_root,
        figures_dir=figures_dir,
        tables=tables,
    )

    summary_payload = {
        "generated_at": utc_now_iso(),
        "db_path": str(db_path),
        "tables_dir": str(tables_dir),
        "figures_dir": str(figures_dir),
        "table_files": sorted(path.name for path in tables_dir.glob("*.csv")),
        "figure_files": sorted(path.name for path in figures_dir.glob("*.png")),
        "figure_manifest_rows": int(len(figure_manifest)),
    }
    (output_root / "chapter4_final_artifacts_summary.json").write_text(
        json.dumps(summary_payload, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(summary_payload, indent=2))


if __name__ == "__main__":
    main()
