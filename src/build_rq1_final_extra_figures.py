from __future__ import annotations

import json
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from build_ch4_final_artifacts import ensure_dir, palette, save_figure, style_matplotlib
from project_utils import PROJECT_ROOT


def build_degree_distribution(actor_df: pd.DataFrame, output_path: Path) -> dict[str, float | int]:
    colors = palette()
    degree_counts = actor_df["total_degree"].astype(int).value_counts().sort_index()

    fig, ax = plt.subplots(figsize=(8.0, 5.0))
    ax.plot(
        degree_counts.index,
        degree_counts.values,
        color=colors["slate"],
        linewidth=1.2,
        alpha=0.9,
        zorder=1,
    )
    ax.scatter(
        degree_counts.index,
        degree_counts.values,
        s=24,
        color=colors["teal"],
        edgecolor="white",
        linewidth=0.4,
        alpha=0.95,
        zorder=2,
    )
    ax.set_xscale("log")
    ax.set_yscale("log")
    ax.set_xlabel("Total degree")
    ax.set_ylabel("Actor count")
    ax.set_title("RQ1 Total Degree Distribution")
    ax.grid(True, which="both", linestyle="--", alpha=0.18)
    ax.text(
        0.98,
        0.96,
        "\n".join(
            [
                f"Actors: {len(actor_df):,}",
                f"Median degree: {int(actor_df['total_degree'].median())}",
                f"Max degree: {int(actor_df['total_degree'].max())}",
            ]
        ),
        transform=ax.transAxes,
        ha="right",
        va="top",
        fontsize=8.5,
        bbox={"facecolor": "white", "edgecolor": colors["light_grey"], "boxstyle": "round,pad=0.35", "alpha": 0.9},
    )

    save_figure(fig, output_path)

    top_frequency = degree_counts.sort_values(ascending=False).head(5)
    return {
        "actor_count": int(len(actor_df)),
        "degree_min": int(actor_df["total_degree"].min()),
        "degree_median": float(actor_df["total_degree"].median()),
        "degree_mean": float(actor_df["total_degree"].mean()),
        "degree_max": int(actor_df["total_degree"].max()),
        "unique_degree_values": int(degree_counts.shape[0]),
        "top_frequency_points": [
            {"degree": int(k), "actor_count": int(v)} for k, v in top_frequency.items()
        ],
    }


def build_nakamoto_curve(
    actor_df: pd.DataFrame,
    inequality_df: pd.DataFrame,
    output_path: Path,
) -> dict[str, float | int]:
    colors = palette()
    posts = actor_df["posts_count"].astype(int).sort_values(ascending=False).to_numpy()
    ranks = np.arange(1, posts.size + 1)
    cumulative_posts = np.cumsum(posts)
    total_posts = int(posts.sum())
    cumulative_share = cumulative_posts / total_posts

    inequality_map = dict(zip(inequality_df["metric"], inequality_df["value"]))
    threshold_share = 0.51
    threshold_actor_count = int(round(float(inequality_map["nakamoto_posts_count_51pct"])))
    threshold_posts = int(cumulative_posts[threshold_actor_count - 1])
    threshold_cumulative_share = float(cumulative_share[threshold_actor_count - 1])
    threshold_actor_share = threshold_actor_count / posts.size

    fig, ax = plt.subplots(figsize=(8.0, 5.0))
    ax.plot(ranks, cumulative_share, color=colors["teal"], linewidth=2.0)
    ax.fill_between(ranks, cumulative_share, color=colors["teal"], alpha=0.12)
    ax.axhline(threshold_share, color=colors["clay"], linestyle="--", linewidth=1.2)
    ax.axvline(threshold_actor_count, color=colors["gold"], linestyle="--", linewidth=1.2)
    ax.scatter(
        [threshold_actor_count],
        [threshold_cumulative_share],
        color=colors["clay"],
        s=40,
        zorder=3,
    )
    ax.annotate(
        f"{threshold_actor_count} actors ({threshold_actor_share * 100:.1f}%)\n"
        f"{threshold_cumulative_share * 100:.1f}% of posts",
        xy=(threshold_actor_count, threshold_cumulative_share),
        xytext=(threshold_actor_count + max(40, posts.size * 0.06), min(0.88, threshold_cumulative_share + 0.12)),
        textcoords="data",
        arrowprops={"arrowstyle": "-", "color": colors["grey"], "linewidth": 0.8},
        fontsize=8.5,
        bbox={"facecolor": "white", "edgecolor": colors["light_grey"], "boxstyle": "round,pad=0.35", "alpha": 0.92},
    )
    ax.set_xlim(1, posts.size)
    ax.set_ylim(0.0, 1.02)
    ax.set_xlabel("Actors ranked by post volume")
    ax.set_ylabel("Cumulative share of posts")
    ax.set_title("RQ1 Nakamoto Cumulative Curve (Posts)")
    ax.yaxis.set_major_formatter(plt.FuncFormatter(lambda y, _: f"{y * 100:.0f}%"))
    ax.grid(True, linestyle="--", alpha=0.18)

    save_figure(fig, output_path)

    return {
        "actor_count": int(posts.size),
        "total_posts": total_posts,
        "threshold_share": threshold_share,
        "threshold_actor_count": threshold_actor_count,
        "threshold_actor_share": threshold_actor_share,
        "threshold_posts": threshold_posts,
        "threshold_cumulative_share": threshold_cumulative_share,
        "top_10_posts": [int(v) for v in posts[:10].tolist()],
    }


def main() -> None:
    style_matplotlib()
    overall_dir = PROJECT_ROOT / "analysis_outputs_post_check" / "rq1_baseline" / "overall"
    figures_dir = ensure_dir(PROJECT_ROOT / "analysis_outputs_post_check" / "figures_final")

    actor_df = pd.read_csv(overall_dir / "actor_metrics.csv")
    inequality_df = pd.read_csv(overall_dir / "inequality_metrics.csv")

    degree_path = figures_dir / "fig_rq1_degree_distribution_loglog.png"
    nakamoto_path = figures_dir / "fig_rq1_nakamoto_cumulative_curve.png"

    summary = {
        "fig_rq1_degree_distribution_loglog.png": build_degree_distribution(actor_df, degree_path),
        "fig_rq1_nakamoto_cumulative_curve.png": build_nakamoto_curve(actor_df, inequality_df, nakamoto_path),
    }
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
