from __future__ import annotations

import json
import math
import sqlite3
from pathlib import Path
from statistics import NormalDist
from typing import Any, Iterable

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from build_ch4_final_artifacts import ensure_dir, palette, save_figure, style_matplotlib
from project_utils import PROJECT_ROOT, resolve_db_path, utc_now_iso


OUTPUT_ROOT = PROJECT_ROOT / "analysis_outputs_candidate_replacements"


def proposal_group(category: str | None, proposal_type: str | None, repo_source: str | None) -> str:
    category_norm = (category or "").strip().lower()
    type_norm = (proposal_type or "").strip().lower()
    repo_norm = (repo_source or "").strip().lower()
    if category_norm == "core":
        return "Core"
    if category_norm == "erc" or repo_norm == "erc":
        return "ERC"
    if type_norm == "meta" or category_norm == "meta":
        return "Meta"
    return "Other"


def gini(values: Iterable[float]) -> float:
    data = [float(v) for v in values if v is not None and float(v) >= 0]
    if not data:
        return 0.0
    total = sum(data)
    if total <= 0:
        return 0.0
    sorted_vals = sorted(data)
    n = len(sorted_vals)
    cumulative = 0.0
    weighted_sum = 0.0
    for index, value in enumerate(sorted_vals, start=1):
        cumulative += value
        weighted_sum += index * value
    return (2.0 * weighted_sum) / (n * cumulative) - (n + 1.0) / n


def shannon_entropy(values: Iterable[float]) -> tuple[float, float]:
    data = [float(v) for v in values if v is not None and float(v) >= 0]
    total = sum(data)
    if total <= 0:
        return 0.0, 0.0
    probs = [value / total for value in data if value > 0]
    entropy = -sum(prob * math.log2(prob) for prob in probs)
    max_entropy = math.log2(len(probs)) if probs else 0.0
    normalized = entropy / max_entropy if max_entropy > 0 else 0.0
    return entropy, normalized


def hhi_from_counts(values: Iterable[float]) -> float:
    data = [float(v) for v in values if v is not None and float(v) > 0]
    total = sum(data)
    if total <= 0:
        return 0.0
    shares = np.array(data, dtype=float) / total
    return float(np.square(shares).sum())


def minimal_top_k(values: Iterable[float], threshold: float = 0.5) -> int:
    data = sorted((float(v) for v in values if v is not None and float(v) > 0), reverse=True)
    total = sum(data)
    if total <= 0:
        return 0
    cumulative = 0.0
    for index, value in enumerate(data, start=1):
        cumulative += value
        if cumulative / total >= threshold:
            return index
    return len(data)


def top_share(values: Iterable[float], k: int) -> float:
    data = sorted((float(v) for v in values if v is not None and float(v) > 0), reverse=True)
    total = sum(data)
    if total <= 0:
        return 0.0
    return float(sum(data[:k]) / total)


def spearman_from_ranks(x: pd.Series, y: pd.Series) -> float:
    return float(x.rank(method="average").corr(y.rank(method="average"), method="pearson"))


def fisher_z_pvalue(r: float, n: int) -> float:
    if n < 4 or pd.isna(r) or abs(r) >= 1:
        return float("nan")
    z = math.atanh(float(r)) * math.sqrt(max(n - 3, 1))
    p_value = float(2.0 * (1.0 - NormalDist().cdf(abs(z))))
    return max(p_value, float(np.finfo(float).tiny))


def cliffs_delta(x: Iterable[float], y: Iterable[float]) -> float:
    x_vals = [float(v) for v in x if pd.notna(v)]
    y_vals = [float(v) for v in y if pd.notna(v)]
    if not x_vals or not y_vals:
        return float("nan")
    wins = 0
    losses = 0
    for xv in x_vals:
        for yv in y_vals:
            if xv > yv:
                wins += 1
            elif xv < yv:
                losses += 1
    return float((wins - losses) / (len(x_vals) * len(y_vals)))


def mann_whitney_summary(x: pd.Series, y: pd.Series) -> dict[str, float | int]:
    x_vals = x.dropna().astype(float).to_numpy()
    y_vals = y.dropna().astype(float).to_numpy()
    n1 = int(len(x_vals))
    n2 = int(len(y_vals))
    if n1 == 0 or n2 == 0:
        return {
            "n1": n1,
            "n2": n2,
            "u_x": float("nan"),
            "p_two_sided": float("nan"),
            "cliffs_delta": float("nan"),
        }

    combined = np.concatenate([x_vals, y_vals])
    ranks = pd.Series(combined).rank(method="average").to_numpy()
    rank_x = float(ranks[:n1].sum())
    u_x = rank_x - (n1 * (n1 + 1) / 2.0)
    mean_u = n1 * n2 / 2.0

    _, counts = np.unique(combined, return_counts=True)
    tie_term = float(np.sum(counts**3 - counts))
    total_n = n1 + n2
    denom = total_n * (total_n - 1)
    tie_adjustment = (tie_term / denom) if denom > 0 else 0.0
    variance_u = (n1 * n2 / 12.0) * ((total_n + 1.0) - tie_adjustment)
    if variance_u <= 0:
        p_value = float("nan")
    else:
        continuity = 0.5 if u_x > mean_u else -0.5
        z = (u_x - mean_u - continuity) / math.sqrt(variance_u)
        p_value = max(float(math.erfc(abs(z) / math.sqrt(2.0))), float(np.finfo(float).tiny))

    return {
        "n1": n1,
        "n2": n2,
        "u_x": float(u_x),
        "p_two_sided": p_value,
        "cliffs_delta": cliffs_delta(x_vals, y_vals),
    }


def format_median_iqr(series: pd.Series, *, digits: int = 3) -> str:
    clean = series.dropna().astype(float)
    if clean.empty:
        return ""
    median = clean.median()
    q1 = clean.quantile(0.25)
    q3 = clean.quantile(0.75)
    return f"{median:.{digits}f} [{q1:.{digits}f}, {q3:.{digits}f}]"


def metric_summary_table(df: pd.DataFrame, metrics: list[str]) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    for metric in metrics:
        clean = df[metric].dropna().astype(float)
        rows.append(
            {
                "metric": metric,
                "n": int(clean.shape[0]),
                "mean": float(clean.mean()) if not clean.empty else float("nan"),
                "median": float(clean.median()) if not clean.empty else float("nan"),
                "q1": float(clean.quantile(0.25)) if not clean.empty else float("nan"),
                "q3": float(clean.quantile(0.75)) if not clean.empty else float("nan"),
                "p90": float(clean.quantile(0.9)) if not clean.empty else float("nan"),
                "min": float(clean.min()) if not clean.empty else float("nan"),
                "max": float(clean.max()) if not clean.empty else float("nan"),
            }
        )
    return pd.DataFrame(rows)


def subgroup_summary(df: pd.DataFrame, group_col: str, metrics: list[str]) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    for group_value, frame in df.groupby(group_col, sort=False):
        row: dict[str, Any] = {group_col: group_value, "proposal_count": int(len(frame))}
        for metric in metrics:
            clean = frame[metric].dropna().astype(float)
            row[f"{metric}_median"] = float(clean.median()) if not clean.empty else float("nan")
            row[f"{metric}_q1"] = float(clean.quantile(0.25)) if not clean.empty else float("nan")
            row[f"{metric}_q3"] = float(clean.quantile(0.75)) if not clean.empty else float("nan")
            row[f"{metric}_mean"] = float(clean.mean()) if not clean.empty else float("nan")
        rows.append(row)
    return pd.DataFrame(rows)


def compact_summary_rows(
    df: pd.DataFrame,
    label: str,
    metrics: list[tuple[str, int]],
) -> dict[str, Any]:
    row: dict[str, Any] = {"segment": label, "proposal_count": int(len(df))}
    for metric, digits in metrics:
        row[metric] = format_median_iqr(df[metric], digits=digits)
    return row


def clean_boxplot(ax: plt.Axes, groups: list[pd.Series], labels: list[str], *, title: str, ylabel: str, box_color: str) -> None:
    bp = ax.boxplot(
        groups,
        tick_labels=labels,
        patch_artist=True,
        widths=0.6,
        showfliers=False,
        medianprops={"color": "#2F3B4A", "linewidth": 1.5},
        whiskerprops={"color": "#7F8790", "linewidth": 1.0},
        capprops={"color": "#7F8790", "linewidth": 1.0},
        boxprops={"linewidth": 1.0},
    )
    for patch in bp["boxes"]:
        patch.set_facecolor(box_color)
        patch.set_edgecolor("#7F8790")
        patch.set_alpha(0.9)
    ax.set_title(title)
    ax.set_ylabel(ylabel)
    ax.grid(True, axis="y", linestyle="--", alpha=0.18)
    ax.grid(False, axis="x")


def load_core_inputs(db_path: Path) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    actor_metrics = pd.read_csv(
        PROJECT_ROOT / "analysis_outputs_post_check" / "rq1_baseline" / "overall" / "actor_metrics.csv",
        usecols=["user_pk", "louvain_community_id"],
    )
    resolution_df = pd.read_csv(PROJECT_ROOT / "analysis_outputs" / "RQ3" / "time_to_resolution_per_proposal.csv")

    with sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True) as conn:
        proposal_posts = pd.read_sql_query(
            """
            SELECT
                p.proposal_number,
                p.title,
                p.status,
                p.status_label_binary,
                p.type,
                p.category,
                p.repo_source,
                t.thread_pk,
                po.post_pk,
                po.user_pk,
                po.created_at
            FROM proposals p
            JOIN threads t ON t.proposal_number = p.proposal_number
            JOIN posts po ON po.thread_pk = t.thread_pk
            WHERE p.proposal_number IS NOT NULL
              AND po.user_pk IS NOT NULL
            ORDER BY p.proposal_number, po.created_at, po.post_pk
            """,
            conn,
        )

    proposal_posts["proposal_number"] = proposal_posts["proposal_number"].astype(int)
    proposal_posts["user_pk"] = proposal_posts["user_pk"].astype(int)
    proposal_posts["post_pk"] = proposal_posts["post_pk"].astype(int)
    proposal_posts["thread_pk"] = proposal_posts["thread_pk"].astype(int)
    try:
        proposal_posts["created_at"] = pd.to_datetime(
            proposal_posts["created_at"],
            format="mixed",
            errors="coerce",
            utc=True,
        )
    except TypeError:
        proposal_posts["created_at"] = pd.to_datetime(proposal_posts["created_at"], errors="coerce", utc=True)
    return proposal_posts, actor_metrics, resolution_df


def build_proposal_level_frames(
    proposal_posts: pd.DataFrame,
    actor_metrics: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    community_lookup = actor_metrics.set_index("user_pk")["louvain_community_id"].to_dict()

    concentration_rows: list[dict[str, Any]] = []
    breadth_rows: list[dict[str, Any]] = []
    early_primary_rows: list[dict[str, Any]] = []
    early_7day_rows: list[dict[str, Any]] = []

    for proposal_number, frame in proposal_posts.groupby("proposal_number", sort=True):
        frame = frame.sort_values(["created_at", "post_pk"], ascending=[True, True]).reset_index(drop=True)
        first = frame.iloc[0]
        group_label = proposal_group(first["category"], first["type"], first["repo_source"])
        outcome = first["status_label_binary"] if pd.notna(first["status_label_binary"]) else None
        total_posts = int(len(frame))
        unique_participants = int(frame["user_pk"].nunique())
        thread_count = int(frame["thread_pk"].nunique())

        participant_counts = frame.groupby("user_pk").size().sort_values(ascending=False)
        concentration_rows.append(
            {
                "proposal_number": int(proposal_number),
                "title": first["title"],
                "status": first["status"],
                "status_label_binary": outcome,
                "proposal_group": group_label,
                "type": first["type"],
                "category": first["category"],
                "repo_source": first["repo_source"],
                "thread_count": thread_count,
                "total_posts": total_posts,
                "unique_participants": unique_participants,
                "top1_actor_share_posts": top_share(participant_counts.tolist(), 1),
                "top3_actor_share_posts": top_share(participant_counts.tolist(), 3),
                "participant_post_gini": gini(participant_counts.tolist()),
                "participant_post_hhi": hhi_from_counts(participant_counts.tolist()),
                "topk_to_50pct_posts": minimal_top_k(participant_counts.tolist(), threshold=0.5),
            }
        )

        community_series = frame["user_pk"].map(community_lookup)
        assigned_mask = community_series.notna()
        assigned_posts = frame.loc[assigned_mask].copy()
        assigned_posts["louvain_community_id"] = community_series.loc[assigned_mask].astype(int).to_numpy()
        if assigned_posts.empty:
            breadth_rows.append(
                {
                    "proposal_number": int(proposal_number),
                    "title": first["title"],
                    "status_label_binary": outcome,
                    "proposal_group": group_label,
                    "total_posts": total_posts,
                    "unique_participants": unique_participants,
                    "community_assignment_post_coverage": 0.0,
                    "represented_louvain_communities": float("nan"),
                    "community_entropy": float("nan"),
                    "dominant_community_share": float("nan"),
                }
            )
        else:
            community_counts = assigned_posts.groupby("louvain_community_id").size().sort_values(ascending=False)
            entropy, _ = shannon_entropy(community_counts.tolist())
            breadth_rows.append(
                {
                    "proposal_number": int(proposal_number),
                    "title": first["title"],
                    "status_label_binary": outcome,
                    "proposal_group": group_label,
                    "total_posts": total_posts,
                    "unique_participants": unique_participants,
                    "community_assignment_post_coverage": float(len(assigned_posts) / total_posts),
                    "represented_louvain_communities": int(community_counts.shape[0]),
                    "community_entropy": entropy,
                    "dominant_community_share": float(community_counts.iloc[0] / len(assigned_posts)),
                }
            )

        primary_window_size = min(total_posts, max(5, int(math.ceil(total_posts * 0.2))))
        primary_frame = frame.head(primary_window_size)
        primary_counts = primary_frame.groupby("user_pk").size().sort_values(ascending=False)
        early_primary_rows.append(
            {
                "proposal_number": int(proposal_number),
                "proposal_group": group_label,
                "status_label_binary": outcome,
                "window_definition": "first_20pct_min5_posts",
                "window_post_count": int(len(primary_frame)),
                "window_days_span": float(
                    ((primary_frame["created_at"].max() - primary_frame["created_at"].min()).total_seconds() / 86400.0)
                    if len(primary_frame) > 1
                    else 0.0
                ),
                "early_unique_participants": int(primary_frame["user_pk"].nunique()),
                "early_top1_share": top_share(primary_counts.tolist(), 1),
                "early_top3_share": top_share(primary_counts.tolist(), 3),
                "early_participant_gini": gini(primary_counts.tolist()),
            }
        )

        timed_frame = frame.dropna(subset=["created_at"]).copy()
        if timed_frame.empty:
            early_7day_rows.append(
                {
                    "proposal_number": int(proposal_number),
                    "proposal_group": group_label,
                    "status_label_binary": outcome,
                    "window_definition": "first_7_days_inclusive",
                    "window_post_count": 0,
                    "window_days_span": float("nan"),
                    "early_unique_participants": float("nan"),
                    "early_top1_share": float("nan"),
                    "early_top3_share": float("nan"),
                    "early_participant_gini": float("nan"),
                }
            )
            continue

        first_post_time = timed_frame["created_at"].iloc[0]
        cutoff_time = first_post_time + pd.Timedelta(days=7)
        early_7 = timed_frame[timed_frame["created_at"] <= cutoff_time].copy()
        counts_7 = early_7.groupby("user_pk").size().sort_values(ascending=False)
        early_7day_rows.append(
            {
                "proposal_number": int(proposal_number),
                "proposal_group": group_label,
                "status_label_binary": outcome,
                "window_definition": "first_7_days_inclusive",
                "window_post_count": int(len(early_7)),
                "window_days_span": float(
                    ((early_7["created_at"].max() - early_7["created_at"].min()).total_seconds() / 86400.0)
                    if len(early_7) > 1
                    else 0.0
                ),
                "early_unique_participants": int(early_7["user_pk"].nunique()) if len(early_7) > 0 else float("nan"),
                "early_top1_share": top_share(counts_7.tolist(), 1),
                "early_top3_share": top_share(counts_7.tolist(), 3),
                "early_participant_gini": gini(counts_7.tolist()) if len(early_7) > 0 else float("nan"),
            }
        )

    return (
        pd.DataFrame(concentration_rows).sort_values("proposal_number"),
        pd.DataFrame(breadth_rows).sort_values("proposal_number"),
        pd.DataFrame(early_primary_rows).sort_values("proposal_number"),
        pd.DataFrame(early_7day_rows).sort_values("proposal_number"),
    )


def build_analysis_a(
    concentration_df: pd.DataFrame,
    out_dir: Path,
) -> dict[str, Any]:
    metrics = [
        "top1_actor_share_posts",
        "top3_actor_share_posts",
        "participant_post_gini",
        "participant_post_hhi",
        "topk_to_50pct_posts",
    ]
    concentration_df.to_csv(out_dir / "analysis_a_proposal_participation_concentration.csv", index=False)

    overall = metric_summary_table(concentration_df, metrics)
    by_group = subgroup_summary(concentration_df, "proposal_group", metrics)
    labeled = concentration_df[concentration_df["status_label_binary"].isin(["accepted", "rejected"])].copy()
    by_outcome = subgroup_summary(labeled, "status_label_binary", metrics)

    outcome_tests: list[dict[str, Any]] = []
    accepted = labeled[labeled["status_label_binary"] == "accepted"]
    rejected = labeled[labeled["status_label_binary"] == "rejected"]
    for metric in metrics:
        test = mann_whitney_summary(accepted[metric], rejected[metric])
        test["metric"] = metric
        outcome_tests.append(test)
    outcome_test_df = pd.DataFrame(outcome_tests)

    compact_metrics = [
        ("top1_actor_share_posts", 3),
        ("top3_actor_share_posts", 3),
        ("participant_post_gini", 3),
        ("participant_post_hhi", 3),
        ("topk_to_50pct_posts", 1),
    ]
    compact_rows = [compact_summary_rows(concentration_df, "Overall", compact_metrics)]
    for label in ["Core", "ERC", "Meta", "Other"]:
        compact_rows.append(compact_summary_rows(concentration_df[concentration_df["proposal_group"] == label], label, compact_metrics))
    for label in ["accepted", "rejected"]:
        compact_rows.append(compact_summary_rows(labeled[labeled["status_label_binary"] == label], label.capitalize(), compact_metrics))
    compact_df = pd.DataFrame(compact_rows)

    overall.to_csv(out_dir / "analysis_a_overall_summary.csv", index=False)
    by_group.to_csv(out_dir / "analysis_a_by_group_summary.csv", index=False)
    by_outcome.to_csv(out_dir / "analysis_a_by_outcome_summary.csv", index=False)
    outcome_test_df.to_csv(out_dir / "analysis_a_outcome_tests.csv", index=False)
    compact_df.to_csv(out_dir / "table_analysis_a_compact.csv", index=False)

    colors = palette()
    fig, axes = plt.subplots(1, 2, figsize=(10.0, 4.8))
    group_order = ["Core", "ERC", "Meta", "Other"]
    group_series = [
        concentration_df.loc[concentration_df["proposal_group"] == label, "top1_actor_share_posts"].dropna()
        for label in group_order
    ]
    clean_boxplot(
        axes[0],
        group_series,
        group_order,
        title="A. Top-1 actor share by proposal group",
        ylabel="Top-1 actor share of posts",
        box_color="#D8DDE3",
    )
    for idx, label in enumerate(group_order, start=1):
        axes[0].text(idx, 0.98, f"n={len(group_series[idx - 1])}", transform=axes[0].get_xaxis_transform(), ha="center", va="top", fontsize=8.5, color=colors["grey"])

    outcome_order = ["accepted", "rejected"]
    outcome_series = [
        labeled.loc[labeled["status_label_binary"] == label, "top1_actor_share_posts"].dropna()
        for label in outcome_order
    ]
    clean_boxplot(
        axes[1],
        outcome_series,
        ["Accepted", "Rejected"],
        title="B. Top-1 actor share by proposal outcome",
        ylabel="Top-1 actor share of posts",
        box_color="#D8E6E5",
    )
    for idx, label in enumerate(outcome_order, start=1):
        axes[1].text(idx, 0.98, f"n={len(outcome_series[idx - 1])}", transform=axes[1].get_xaxis_transform(), ha="center", va="top", fontsize=8.5, color=colors["grey"])

    fig.suptitle("Proposal-Level Participation Concentration", y=1.03, fontsize=13)
    fig.tight_layout()
    save_figure(fig, out_dir / "fig_analysis_a_top1_share_boxplots.png")

    return {
        "proposal_count": int(len(concentration_df)),
        "labeled_outcome_count": int(len(labeled)),
        "strongest_outcome_metric": outcome_test_df.sort_values("p_two_sided").iloc[0].to_dict() if not outcome_test_df.empty else None,
    }


def build_analysis_b(
    breadth_df: pd.DataFrame,
    out_dir: Path,
) -> dict[str, Any]:
    metrics = [
        "represented_louvain_communities",
        "community_entropy",
        "dominant_community_share",
        "community_assignment_post_coverage",
    ]
    breadth_df.to_csv(out_dir / "analysis_b_proposal_community_breadth.csv", index=False)

    overall = metric_summary_table(breadth_df, metrics)
    by_group = subgroup_summary(breadth_df, "proposal_group", metrics)
    labeled = breadth_df[breadth_df["status_label_binary"].isin(["accepted", "rejected"])].copy()
    by_outcome = subgroup_summary(labeled, "status_label_binary", metrics)

    outcome_tests: list[dict[str, Any]] = []
    accepted = labeled[labeled["status_label_binary"] == "accepted"]
    rejected = labeled[labeled["status_label_binary"] == "rejected"]
    for metric in ["represented_louvain_communities", "community_entropy", "dominant_community_share"]:
        test = mann_whitney_summary(accepted[metric], rejected[metric])
        test["metric"] = metric
        outcome_tests.append(test)
    outcome_test_df = pd.DataFrame(outcome_tests)

    compact_metrics = [
        ("represented_louvain_communities", 1),
        ("community_entropy", 3),
        ("dominant_community_share", 3),
        ("community_assignment_post_coverage", 3),
    ]
    compact_rows = [compact_summary_rows(breadth_df, "Overall", compact_metrics)]
    for label in ["Core", "ERC", "Meta", "Other"]:
        compact_rows.append(compact_summary_rows(breadth_df[breadth_df["proposal_group"] == label], label, compact_metrics))
    for label in ["accepted", "rejected"]:
        compact_rows.append(compact_summary_rows(labeled[labeled["status_label_binary"] == label], label.capitalize(), compact_metrics))
    compact_df = pd.DataFrame(compact_rows)

    overall.to_csv(out_dir / "analysis_b_overall_summary.csv", index=False)
    by_group.to_csv(out_dir / "analysis_b_by_group_summary.csv", index=False)
    by_outcome.to_csv(out_dir / "analysis_b_by_outcome_summary.csv", index=False)
    outcome_test_df.to_csv(out_dir / "analysis_b_outcome_tests.csv", index=False)
    compact_df.to_csv(out_dir / "table_analysis_b_compact.csv", index=False)

    colors = palette()
    fig, axes = plt.subplots(1, 2, figsize=(10.0, 4.8))
    group_order = ["Core", "ERC", "Meta", "Other"]
    group_series = [
        breadth_df.loc[breadth_df["proposal_group"] == label, "community_entropy"].dropna()
        for label in group_order
    ]
    clean_boxplot(
        axes[0],
        group_series,
        group_order,
        title="A. Community entropy by proposal group",
        ylabel="Community entropy",
        box_color="#D8DDE3",
    )
    for idx, label in enumerate(group_order, start=1):
        axes[0].text(idx, 0.98, f"n={len(group_series[idx - 1])}", transform=axes[0].get_xaxis_transform(), ha="center", va="top", fontsize=8.5, color=colors["grey"])

    outcome_order = ["accepted", "rejected"]
    outcome_series = [
        labeled.loc[labeled["status_label_binary"] == label, "community_entropy"].dropna()
        for label in outcome_order
    ]
    clean_boxplot(
        axes[1],
        outcome_series,
        ["Accepted", "Rejected"],
        title="B. Community entropy by proposal outcome",
        ylabel="Community entropy",
        box_color="#D8E6E5",
    )
    for idx, label in enumerate(outcome_order, start=1):
        axes[1].text(idx, 0.98, f"n={len(outcome_series[idx - 1])}", transform=axes[1].get_xaxis_transform(), ha="center", va="top", fontsize=8.5, color=colors["grey"])

    fig.suptitle("Community Breadth Per Proposal", y=1.03, fontsize=13)
    fig.tight_layout()
    save_figure(fig, out_dir / "fig_analysis_b_community_entropy_boxplots.png")

    return {
        "proposal_count": int(len(breadth_df)),
        "labeled_outcome_count": int(len(labeled)),
        "median_coverage": float(breadth_df["community_assignment_post_coverage"].median()),
        "strongest_outcome_metric": outcome_test_df.sort_values("p_two_sided").iloc[0].to_dict() if not outcome_test_df.empty else None,
    }


def build_analysis_c(
    primary_df: pd.DataFrame,
    sensitivity_df: pd.DataFrame,
    resolution_df: pd.DataFrame,
    out_dir: Path,
) -> dict[str, Any]:
    primary_df.to_csv(out_dir / "analysis_c_early_concentration_primary.csv", index=False)
    sensitivity_df.to_csv(out_dir / "analysis_c_early_concentration_sensitivity_7day.csv", index=False)

    resolution_merge = resolution_df[["proposal_number", "time_to_resolution_days"]].copy()
    primary_speed = primary_df.merge(resolution_merge, on="proposal_number", how="inner")
    sensitivity_speed = sensitivity_df.merge(resolution_merge, on="proposal_number", how="inner")

    labeled_primary = primary_df[primary_df["status_label_binary"].isin(["accepted", "rejected"])].copy()
    labeled_sensitivity = sensitivity_df[sensitivity_df["status_label_binary"].isin(["accepted", "rejected"])].copy()

    metrics = ["early_unique_participants", "early_top1_share", "early_top3_share", "early_participant_gini"]
    result_rows: list[dict[str, Any]] = []

    def add_outcome_results(frame: pd.DataFrame, window_label: str) -> None:
        accepted = frame[frame["status_label_binary"] == "accepted"]
        rejected = frame[frame["status_label_binary"] == "rejected"]
        for metric in metrics:
            test = mann_whitney_summary(accepted[metric], rejected[metric])
            result_rows.append(
                {
                    "window": window_label,
                    "target": "proposal_outcome_accepted_vs_rejected",
                    "metric": metric,
                    "n": int(len(frame)),
                    "accepted_median": float(accepted[metric].median()) if not accepted.empty else float("nan"),
                    "rejected_median": float(rejected[metric].median()) if not rejected.empty else float("nan"),
                    "effect_size_cliffs_delta": test["cliffs_delta"],
                    "p_two_sided": test["p_two_sided"],
                    "association": float("nan"),
                }
            )

    def add_speed_results(frame: pd.DataFrame, window_label: str) -> None:
        for metric in metrics:
            subset = frame[[metric, "time_to_resolution_days"]].dropna()
            rho = spearman_from_ranks(subset[metric], subset["time_to_resolution_days"]) if not subset.empty else float("nan")
            r = float(subset[metric].corr(subset["time_to_resolution_days"], method="pearson")) if not subset.empty else float("nan")
            result_rows.append(
                {
                    "window": window_label,
                    "target": "time_to_resolution_days",
                    "metric": metric,
                    "n": int(len(subset)),
                    "accepted_median": float("nan"),
                    "rejected_median": float("nan"),
                    "effect_size_cliffs_delta": float("nan"),
                    "p_two_sided": fisher_z_pvalue(rho, len(subset)),
                    "association": rho,
                    "pearson_r": r,
                    "pearson_p": fisher_z_pvalue(r, len(subset)),
                }
            )

    add_outcome_results(labeled_primary, "primary_first_20pct_min5_posts")
    add_speed_results(primary_speed, "primary_first_20pct_min5_posts")
    add_outcome_results(labeled_sensitivity, "sensitivity_first_7_days")
    add_speed_results(sensitivity_speed, "sensitivity_first_7_days")

    results_df = pd.DataFrame(result_rows)
    results_df.to_csv(out_dir / "table_analysis_c_results.csv", index=False)

    operational_lines = [
        "Analysis C operational definition",
        "Primary early window: first max(5, ceil(20% of actor-attributed posts)) posts, capped at total posts.",
        "Sensitivity early window: all actor-attributed posts within 7 days of the first post timestamp, inclusive.",
        "Outcome comparison sample: proposals with accepted/rejected binary labels and scraped discussion threads.",
        "Speed comparison sample: proposals present in accepted RQ3 time_to_resolution_per_proposal.csv (final-status governance-speed subset).",
    ]
    (out_dir / "analysis_c_operational_definition.txt").write_text("\n".join(operational_lines) + "\n", encoding="utf-8")

    strongest = results_df.copy()
    strongest["abs_association"] = strongest["association"].abs().fillna(0.0)
    strongest["abs_effect"] = strongest["effect_size_cliffs_delta"].abs().fillna(0.0)
    strongest["signal_strength"] = strongest[["abs_association", "abs_effect"]].max(axis=1)
    strongest = strongest.sort_values(["p_two_sided", "signal_strength"], ascending=[True, False])

    top_result = strongest.iloc[0].to_dict() if not strongest.empty else None
    figure_path = None
    if top_result is not None:
        metric = str(top_result["metric"])
        target = str(top_result["target"])
        p_val = top_result["p_two_sided"]
        signal = top_result["signal_strength"]
        if target == "proposal_outcome_accepted_vs_rejected" and pd.notna(p_val) and p_val < 0.05 and signal >= 0.2:
            colors = palette()
            fig, ax = plt.subplots(figsize=(6.4, 4.8))
            accepted = labeled_primary.loc[labeled_primary["status_label_binary"] == "accepted", metric].dropna()
            rejected = labeled_primary.loc[labeled_primary["status_label_binary"] == "rejected", metric].dropna()
            clean_boxplot(
                ax,
                [accepted, rejected],
                ["Accepted", "Rejected"],
                title=f"Early {metric.replace('_', ' ')} by proposal outcome",
                ylabel=metric.replace("_", " "),
                box_color="#D8E6E5",
            )
            ax.text(1, 0.98, f"n={len(accepted)}", transform=ax.get_xaxis_transform(), ha="center", va="top", fontsize=8.5, color=colors["grey"])
            ax.text(2, 0.98, f"n={len(rejected)}", transform=ax.get_xaxis_transform(), ha="center", va="top", fontsize=8.5, color=colors["grey"])
            fig.tight_layout()
            figure_path = out_dir / "fig_analysis_c_strongest_signal.png"
            save_figure(fig, figure_path)
        elif target == "time_to_resolution_days" and pd.notna(p_val) and p_val < 0.05 and signal >= 0.2:
            fig, ax = plt.subplots(figsize=(6.4, 4.8))
            plot_df = primary_speed[[metric, "time_to_resolution_days"]].dropna().copy()
            summary = (
                plot_df.groupby(metric, as_index=False)
                .agg(
                    proposal_count=("time_to_resolution_days", "count"),
                    median_days=("time_to_resolution_days", "median"),
                    q1_days=("time_to_resolution_days", lambda s: float(s.quantile(0.25))),
                    q3_days=("time_to_resolution_days", lambda s: float(s.quantile(0.75))),
                )
                .sort_values(metric)
            )
            ax.fill_between(summary[metric], summary["q1_days"], summary["q3_days"], color="#D8DDE3", alpha=0.85, zorder=1)
            ax.plot(summary[metric], summary["median_days"], color=palette()["slate"], linewidth=1.8, zorder=2)
            ax.scatter(
                summary[metric],
                summary["median_days"],
                s=summary["proposal_count"] * 7.0,
                color=palette()["teal"],
                edgecolor="white",
                linewidth=0.4,
                alpha=0.95,
                zorder=3,
            )
            ax.set_title("Early participation breadth and time-to-resolution")
            ax.set_xlabel("Early unique participants (primary window)")
            ax.set_ylabel("Time to resolution (days)")
            ax.grid(True, axis="y", linestyle="--", alpha=0.18)
            ax.grid(False, axis="x")
            ax.text(
                0.98,
                0.04,
                f"Spearman rho = {top_result['association']:.3f}\nPoint size = proposals at each x",
                transform=ax.transAxes,
                ha="right",
                va="bottom",
                fontsize=8.5,
                color=palette()["grey"],
            )
            fig.tight_layout()
            figure_path = out_dir / "fig_analysis_c_strongest_signal.png"
            save_figure(fig, figure_path)

    if figure_path is None:
        (out_dir / "analysis_c_no_figure_note.txt").write_text(
            "No Analysis C figure was generated because no early-window association cleared the threshold for a defensible main-text visual.\n",
            encoding="utf-8",
        )

    return {
        "primary_outcome_rows": int(len(labeled_primary)),
        "primary_speed_rows": int(len(primary_speed)),
        "sensitivity_outcome_rows": int(len(labeled_sensitivity)),
        "sensitivity_speed_rows": int(len(sensitivity_speed)),
        "strongest_result": top_result,
        "figure_generated": bool(figure_path is not None),
    }


def rank_analyses(summary_a: dict[str, Any], summary_b: dict[str, Any], summary_c: dict[str, Any], out_dir: Path) -> list[dict[str, Any]]:
    ranking = []
    for label, summary in [("A", summary_a), ("B", summary_b), ("C", summary_c)]:
        if label in {"A", "B"}:
            strongest = summary.get("strongest_outcome_metric") or {}
            p_value = strongest.get("p_two_sided", float("nan"))
            effect = abs(float(strongest.get("cliffs_delta", float("nan")))) if pd.notna(strongest.get("cliffs_delta")) else 0.0
            score = (1.0 - min(float(p_value), 1.0)) + effect if pd.notna(p_value) else effect
            ranking.append(
                {
                    "analysis": label,
                    "score": float(score),
                    "headline_metric": strongest.get("metric"),
                    "headline_p_value": p_value,
                    "headline_effect": strongest.get("cliffs_delta"),
                }
            )
        else:
            strongest = summary.get("strongest_result") or {}
            p_value = strongest.get("p_two_sided", float("nan"))
            signal = strongest.get("signal_strength", float("nan"))
            score = (1.0 - min(float(p_value), 1.0)) + (float(signal) if pd.notna(signal) else 0.0) if pd.notna(p_value) else 0.0
            ranking.append(
                {
                    "analysis": label,
                    "score": float(score),
                    "headline_metric": strongest.get("metric"),
                    "headline_p_value": p_value,
                    "headline_effect": strongest.get("effect_size_cliffs_delta", strongest.get("association")),
                }
            )
    ranking = sorted(ranking, key=lambda item: item["score"], reverse=True)
    pd.DataFrame(ranking).to_csv(out_dir / "candidate_replacements_ranking.csv", index=False)
    return ranking


def main() -> None:
    style_matplotlib()
    db_path = resolve_db_path(None)
    ensure_dir(OUTPUT_ROOT)
    analysis_a_dir = ensure_dir(OUTPUT_ROOT / "analysis_a")
    analysis_b_dir = ensure_dir(OUTPUT_ROOT / "analysis_b")
    analysis_c_dir = ensure_dir(OUTPUT_ROOT / "analysis_c")

    proposal_posts, actor_metrics, resolution_df = load_core_inputs(db_path)
    concentration_df, breadth_df, early_primary_df, early_7day_df = build_proposal_level_frames(proposal_posts, actor_metrics)

    summary_a = build_analysis_a(concentration_df, analysis_a_dir)
    summary_b = build_analysis_b(breadth_df, analysis_b_dir)
    summary_c = build_analysis_c(early_primary_df, early_7day_df, resolution_df, analysis_c_dir)
    ranking = rank_analyses(summary_a, summary_b, summary_c, OUTPUT_ROOT)

    run_summary = {
        "generated_at": utc_now_iso(),
        "db_path": str(db_path),
        "output_root": str(OUTPUT_ROOT),
        "proposal_rows_with_scraped_threads": int(concentration_df.shape[0]),
        "analysis_a": summary_a,
        "analysis_b": summary_b,
        "analysis_c": summary_c,
        "ranking": ranking,
    }
    (OUTPUT_ROOT / "candidate_replacements_run_summary.json").write_text(json.dumps(run_summary, indent=2), encoding="utf-8")
    print(json.dumps(run_summary, indent=2))


if __name__ == "__main__":
    main()
