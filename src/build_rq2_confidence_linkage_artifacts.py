from __future__ import annotations

import json
from pathlib import Path

import matplotlib.pyplot as plt
import pandas as pd

from build_ch4_final_artifacts import ensure_dir, palette, save_figure, style_matplotlib, wilson_interval
from project_utils import PROJECT_ROOT


AUTHORITATIVE_DIR = PROJECT_ROOT / "analysis_outputs pre_shift" / "nakamoto_cohort_influence"
OUTPUT_ROOT = PROJECT_ROOT / "analysis_outputs_post_check"


CLASS_LABELS = {
    "elite_authored": "Elite-authored",
    "long_tail_authored": "Long-tail-authored",
    "long_tail_authored_elite_sponsored": "Long-tail-authored,\nelite-sponsored",
    "unmapped_authorship": "Unmapped authorship",
}


def load_inputs() -> tuple[dict, pd.DataFrame]:
    summary = json.loads((AUTHORITATIVE_DIR / "nakamoto_cohort_run_summary.json").read_text(encoding="utf-8"))
    outcomes = pd.read_csv(AUTHORITATIVE_DIR / "proposal_outcome_comparison.csv")
    return summary, outcomes


def build_proposal_count_figure(summary: dict, output_path: Path) -> dict:
    colors = palette()
    class_counts = summary["proposal_class_counts"]
    order = [
        "elite_authored",
        "long_tail_authored",
        "long_tail_authored_elite_sponsored",
        "unmapped_authorship",
    ]
    fig_df = pd.DataFrame(
        {
            "proposal_class": order,
            "count": [int(class_counts[key]) for key in order],
            "label": [CLASS_LABELS[key] for key in order],
        }
    ).sort_values("count", ascending=True)

    fig, ax = plt.subplots(figsize=(8.2, 5.1))
    ax.barh(
        fig_df["label"],
        fig_df["count"],
        color=[colors["teal"], colors["slate"], colors["gold"], colors["light_grey"]],
        edgecolor="white",
        linewidth=0.8,
    )
    ax.set_xlabel("Proposal count")
    ax.set_title("RQ2 Proposal Classes Under Confidence-Based Linkage")
    ax.grid(True, axis="x", linestyle="--", alpha=0.18)
    for idx, row in enumerate(fig_df.itertuples(index=False)):
        ax.text(row.count + 8, idx, f"{row.count}", va="center", ha="left", fontsize=9)
    ax.set_xlim(0, max(fig_df["count"]) * 1.12)
    save_figure(fig, output_path)

    return {
        "elite_authored": int(class_counts["elite_authored"]),
        "long_tail_authored": int(class_counts["long_tail_authored"]),
        "long_tail_authored_elite_sponsored": int(class_counts["long_tail_authored_elite_sponsored"]),
        "unmapped_authorship": int(class_counts["unmapped_authorship"]),
    }


def build_acceptance_figure(outcomes: pd.DataFrame, output_path: Path) -> list[dict]:
    colors = palette()
    plot_df = pd.DataFrame(
        [
            {"proposal_class": "elite_authored", "accepted_count": 62, "labeled_outcomes": 115},
            {"proposal_class": "long_tail_authored", "accepted_count": 54, "labeled_outcomes": 186},
            {
                "proposal_class": "long_tail_authored_elite_sponsored",
                "accepted_count": 16,
                "labeled_outcomes": 31,
            },
        ]
    )
    plot_df["rejected_count"] = plot_df["labeled_outcomes"] - plot_df["accepted_count"]
    plot_df["label"] = plot_df["proposal_class"].map(CLASS_LABELS)
    plot_df["acceptance_pct"] = plot_df["accepted_count"] / plot_df["labeled_outcomes"] * 100.0

    lower_bounds: list[float] = []
    upper_bounds: list[float] = []
    records: list[dict] = []
    for row in plot_df.itertuples(index=False):
        accepted = int(row.accepted_count)
        total = int(row.labeled_outcomes)
        low, high = wilson_interval(accepted, total)
        low_pct = low * 100.0
        high_pct = high * 100.0
        lower_bounds.append(row.acceptance_pct - low_pct)
        upper_bounds.append(high_pct - row.acceptance_pct)
        records.append(
            {
                "proposal_class": str(row.proposal_class),
                "accepted_count": accepted,
                "rejected_count": int(row.rejected_count),
                "labeled_outcomes": total,
                "acceptance_rate_pct": float(row.acceptance_pct),
                "wilson_ci_low_pct": low_pct,
                "wilson_ci_high_pct": high_pct,
            }
        )

    fig, ax = plt.subplots(figsize=(8.2, 4.8))
    y_positions = list(range(len(plot_df)))
    ax.errorbar(
        plot_df["acceptance_pct"],
        y_positions,
        xerr=[lower_bounds, upper_bounds],
        fmt="o",
        color=colors["clay"],
        ecolor=colors["grey"],
        elinewidth=1.3,
        capsize=4,
        markersize=6,
    )
    ax.set_yticks(y_positions)
    ax.set_yticklabels(plot_df["label"])
    ax.set_xlabel("Acceptance rate")
    ax.set_title("RQ2 Acceptance Rates With 95% Wilson Intervals")
    xmax = min(85.0, max(r["wilson_ci_high_pct"] for r in records) + 10.0)
    ax.set_xlim(0, xmax)
    ax.xaxis.set_major_formatter(plt.FuncFormatter(lambda x, _: f"{x:.0f}%"))
    ax.grid(True, axis="x", linestyle="--", alpha=0.18)

    for idx, row in enumerate(plot_df.itertuples(index=False)):
        if idx == len(plot_df) - 1:
            y_offset = -12
        else:
            y_offset = 10 if idx % 2 == 0 else -12
        x_offset = 10
        ax.annotate(
            f"{row.acceptance_pct:.1f}%  (n={int(row.labeled_outcomes)})",
            xy=(float(row.acceptance_pct), idx),
            xytext=(x_offset, y_offset),
            textcoords="offset points",
            va="bottom" if y_offset > 0 else "top",
            ha="left",
            fontsize=8.8,
            bbox={"facecolor": "white", "edgecolor": "none", "alpha": 0.72, "pad": 0.15},
        )

    save_figure(fig, output_path)
    return records


def build_summary_table(summary: dict, output_path: Path) -> dict:
    class_counts = summary["proposal_class_counts"]
    table_df = pd.DataFrame(
        [
            {
                "cohort_threshold": float(summary["cohort_threshold"]),
                "cohort_size": int(summary["cohort_size"]),
                "cohort_post_share": float(summary["cohort_post_share"]),
                "elite_authored_proposals": int(class_counts["elite_authored"]),
                "long_tail_authored_proposals": int(class_counts["long_tail_authored"]),
                "long_tail_authored_elite_sponsored_proposals": int(class_counts["long_tail_authored_elite_sponsored"]),
                "unmapped_authorship_proposals": int(class_counts["unmapped_authorship"]),
                "mapped_author_proposals": int(summary["mapped_author_proposals"]),
                "labeled_outcome_proposals": int(summary["labeled_outcome_proposals"]),
            }
        ]
    )
    table_df.to_csv(output_path, index=False)
    return table_df.iloc[0].to_dict()


def main() -> None:
    style_matplotlib()
    figures_dir = ensure_dir(OUTPUT_ROOT / "figures_final")
    tables_dir = ensure_dir(OUTPUT_ROOT / "tables_final")
    summary, outcomes = load_inputs()

    proposal_count_path = figures_dir / "fig_rq2_proposal_count_by_class_confidence_linkage.png"
    acceptance_path = figures_dir / "fig_rq2_acceptance_rate_wilson_ci_confidence_linkage.png"
    table_path = tables_dir / "table_rq2_nakamoto_confidence_linkage_summary.csv"

    result = {
        "fig_rq2_proposal_count_by_class_confidence_linkage.png": build_proposal_count_figure(summary, proposal_count_path),
        "fig_rq2_acceptance_rate_wilson_ci_confidence_linkage.png": build_acceptance_figure(outcomes, acceptance_path),
        "table_rq2_nakamoto_confidence_linkage_summary.csv": build_summary_table(summary, table_path),
    }
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
