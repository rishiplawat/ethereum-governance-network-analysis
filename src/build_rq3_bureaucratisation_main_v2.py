from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from build_ch4_final_artifacts import actor_display, ensure_dir, palette, save_figure, style_matplotlib
from project_utils import PROJECT_ROOT


def main() -> None:
    style_matplotlib()
    colors = palette()

    rq3_path = PROJECT_ROOT / "analysis_outputs" / "RQ3" / "bureaucratisation_yearly_top10_pagerank.csv"
    output_path = ensure_dir(PROJECT_ROOT / "analysis_outputs_post_check" / "figures_final") / "fig_rq3_bureaucratisation_main_v2.png"
    db_path = PROJECT_ROOT / "eip_network.db"

    bureau_top10 = pd.read_csv(rq3_path)
    bureau_top10["user_pk"] = bureau_top10["user_pk"].astype(int)
    bureau_top10["year"] = bureau_top10["year"].astype(int)
    bureau_top10["rank"] = bureau_top10["rank"].astype(int)
    bureau_top10["pagerank_score"] = bureau_top10["pagerank_score"].astype(float)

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

    bureau_plot = bureau_top10.copy()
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
        bureau_plot.groupby("display_short", as_index=False)
        .agg(
            appearances=("year", "count"),
            mean_rank=("rank", "mean"),
            mean_pagerank=("pagerank_score", "mean"),
        )
        .sort_values(["appearances", "mean_rank", "display_short"], ascending=[False, True, True])
    )
    top_actors = actor_stats.head(12)["display_short"].tolist()
    all_years = sorted(bureau_plot["year"].unique().tolist())

    pivot = (
        bureau_plot[bureau_plot["display_short"].isin(top_actors)]
        .pivot_table(index="display_short", columns="year", values="pagerank_score", aggfunc="max")
        .reindex(top_actors)
        .reindex(columns=all_years)
    )
    years = list(pivot.columns)

    cmap = plt.cm.Blues.copy()
    cmap.set_bad(color="#F8F9FB")
    masked = np.ma.masked_invalid(pivot.to_numpy(dtype=float))

    fig_height = max(5.0, 0.42 * len(top_actors) + 1.6)
    fig, ax = plt.subplots(figsize=(9.4, fig_height))
    im = ax.imshow(masked, aspect="auto", cmap=cmap, interpolation="nearest")

    ax.set_xticks(range(len(years)))
    ax.set_xticklabels([str(year) for year in years], rotation=0)
    ax.set_yticks(range(len(top_actors)))
    ax.set_yticklabels(top_actors)
    ax.set_xlabel("Year")
    ax.set_ylabel("Actor PID")
    ax.set_title("Recurring Top-12 PageRank Actors Over Time", pad=10)

    ax.set_xticks(np.arange(-0.5, len(years), 1), minor=True)
    ax.set_yticks(np.arange(-0.5, len(top_actors), 1), minor=True)
    ax.grid(which="minor", color="white", linestyle="-", linewidth=1.0)
    ax.tick_params(which="minor", bottom=False, left=False)

    cbar = fig.colorbar(im, ax=ax, fraction=0.035, pad=0.02)
    cbar.set_label("PageRank score")

    note = (
        f"Actors shown: top 12 recurring entries across yearly top-10 lists\n"
        f"Sorted by appearances, then average rank"
    )
    ax.text(
        1.0,
        -0.11,
        note,
        transform=ax.transAxes,
        ha="right",
        va="top",
        fontsize=8.5,
        color=colors["grey"],
    )

    save_figure(fig, output_path)

    summary = {
        "output_path": str(output_path),
        "source_csv": str(rq3_path),
        "top_actors": top_actors,
        "actor_stats": actor_stats.head(12).to_dict(orient="records"),
        "years": years,
    }
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
