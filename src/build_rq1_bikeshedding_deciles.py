from __future__ import annotations

from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.lines import Line2D
from matplotlib.patches import Patch

from build_ch4_final_artifacts import ensure_dir, palette, save_figure, style_matplotlib
from project_utils import PROJECT_ROOT


def spearman_from_ranks(x: pd.Series, y: pd.Series) -> float:
    return float(x.rank(method="average").corr(y.rank(method="average"), method="pearson"))


def build_decile_summary(df: pd.DataFrame) -> pd.DataFrame:
    ordered = df.sort_values(["complexity_score", "proposal_number"], ascending=[True, True]).reset_index(drop=True)
    ordered["complexity_decile"] = pd.qcut(ordered.index + 1, 10, labels=False) + 1
    summary = (
        ordered.groupby("complexity_decile", as_index=False)
        .agg(
            n=("proposal_number", "count"),
            complexity_min=("complexity_score", "min"),
            complexity_max=("complexity_score", "max"),
            total_posts_median=("total_posts", "median"),
            total_posts_q1=("total_posts", lambda s: s.quantile(0.25)),
            total_posts_q3=("total_posts", lambda s: s.quantile(0.75)),
            total_posts_p90=("total_posts", lambda s: s.quantile(0.9)),
            participants_median=("number_of_unique_participants", "median"),
            participants_q1=("number_of_unique_participants", lambda s: s.quantile(0.25)),
            participants_q3=("number_of_unique_participants", lambda s: s.quantile(0.75)),
            participants_p90=("number_of_unique_participants", lambda s: s.quantile(0.9)),
        )
    )
    return summary


def main() -> None:
    style_matplotlib()
    colors = palette()

    data_path = PROJECT_ROOT / "analysis_outputs_post_check" / "bikeshedding_effect" / "bikeshedding_proposal_metrics.csv"
    figures_dir = ensure_dir(PROJECT_ROOT / "analysis_outputs_post_check" / "figures_final")

    output_path = figures_dir / "fig_rq1_bikeshedding_deciles.png"
    note_path = figures_dir / "fig_rq1_bikeshedding_deciles_notes.txt"

    df = pd.read_csv(data_path)
    summary = build_decile_summary(df)
    x = summary["complexity_decile"].to_numpy(dtype=float)

    pearson_posts = float(df["complexity_score"].corr(df["total_posts"], method="pearson"))
    spearman_posts = spearman_from_ranks(df["complexity_score"], df["total_posts"])
    pearson_participants = float(df["complexity_score"].corr(df["number_of_unique_participants"], method="pearson"))
    spearman_participants = spearman_from_ranks(df["complexity_score"], df["number_of_unique_participants"])

    fig, axes = plt.subplots(1, 2, figsize=(10.2, 4.8), sharex=True)
    panels = [
        {
            "ax": axes[0],
            "median": summary["total_posts_median"].to_numpy(dtype=float),
            "q1": summary["total_posts_q1"].to_numpy(dtype=float),
            "q3": summary["total_posts_q3"].to_numpy(dtype=float),
            "p90": summary["total_posts_p90"].to_numpy(dtype=float),
            "ylabel": "Total posts",
            "title": "A. Complexity deciles vs total posts",
            "line_color": colors["slate"],
            "fill_color": colors["light_grey"],
        },
        {
            "ax": axes[1],
            "median": summary["participants_median"].to_numpy(dtype=float),
            "q1": summary["participants_q1"].to_numpy(dtype=float),
            "q3": summary["participants_q3"].to_numpy(dtype=float),
            "p90": summary["participants_p90"].to_numpy(dtype=float),
            "ylabel": "Unique participants",
            "title": "B. Complexity deciles vs unique participants",
            "line_color": colors["teal"],
            "fill_color": "#D8E6E5",
        },
    ]

    for panel in panels:
        ax = panel["ax"]
        ax.vlines(x, panel["q1"], panel["q3"], color=panel["fill_color"], linewidth=14, alpha=0.95, zorder=1)
        ax.plot(
            x,
            panel["median"],
            color=panel["line_color"],
            linewidth=1.0,
            alpha=0.45,
            zorder=2,
        )
        ax.scatter(x, panel["median"], color=panel["line_color"], s=28, zorder=3)
        ax.scatter(
            x,
            panel["p90"],
            color=colors["clay"],
            marker="D",
            s=26,
            zorder=4,
        )
        ax.set_title(panel["title"])
        ax.set_xlabel("Complexity decile")
        ax.set_ylabel(panel["ylabel"])
        ax.set_xticks(x)
        ax.set_xticklabels([str(int(v)) for v in x])
        ax.set_xlim(1, 10)
        ax.grid(True, axis="y", linestyle="--", alpha=0.18)
        ax.grid(False, axis="x")

    legend_handles = [
        Patch(facecolor=colors["light_grey"], edgecolor=colors["light_grey"], label="Interquartile range"),
        Line2D([0], [0], color=panels[0]["line_color"], marker="o", linewidth=1.0, alpha=0.7, label="Median"),
        Line2D([0], [0], color=colors["clay"], marker="D", linewidth=0, label="90th percentile"),
    ]
    fig.legend(legend_handles, [h.get_label() for h in legend_handles], loc="upper center", ncol=3, frameon=False, bbox_to_anchor=(0.5, 1.02))
    fig.suptitle("Bikeshedding Decile Summary", y=1.08, fontsize=13)
    fig.text(0.5, 0.01, "Decile 1 = least complex proposals; decile 10 = most complex proposals", ha="center", fontsize=9, color=colors["grey"])
    fig.tight_layout()
    save_figure(fig, output_path)

    note_lines = [
        "Accepted post-check bikeshedding decile figure metadata",
        f"Source dataset: {data_path}",
        f"Proposal rows: {len(df)}",
        "Deciles: equal-count bins over ascending complexity_score ranks",
        f"Overall correlations, complexity vs total_posts: Pearson={pearson_posts:.4f}, Spearman={spearman_posts:.4f}",
        f"Overall correlations, complexity vs number_of_unique_participants: Pearson={pearson_participants:.4f}, Spearman={spearman_participants:.4f}",
        "Figure encoding: line=median, ribbon=interquartile range, dashed line/diamond=90th percentile",
    ]
    note_path.write_text("\n".join(note_lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
