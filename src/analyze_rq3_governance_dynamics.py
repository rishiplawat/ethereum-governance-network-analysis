from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from project_utils import PROJECT_ROOT, connect_ro, resolve_db_path, utc_now_iso


SECONDS_PER_DAY = 86400.0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run advanced RQ3 governance-dynamics analyses (time-to-resolution and burstiness)."
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="Path to SQLite DB (default: project root eip_network.db or EIP_DB_PATH env var).",
    )
    parser.add_argument(
        "--output-dir",
        default="analysis_outputs/RQ3",
        help="Output directory for generated artifacts.",
    )
    parser.add_argument(
        "--platforms",
        default="magicians,github",
        help="Comma-separated platforms to include.",
    )
    parser.add_argument(
        "--final-statuses",
        default="final",
        help="Comma-separated proposal statuses treated as resolved/final.",
    )
    parser.add_argument(
        "--spike-z-threshold",
        type=float,
        default=2.0,
        help="Z-score threshold for weekly spike detection.",
    )
    parser.add_argument(
        "--spike-percentile",
        type=float,
        default=95.0,
        help="Percentile threshold (diagnostic) for weekly spike detection.",
    )
    parser.add_argument(
        "--resolution-gap-days",
        type=float,
        default=180.0,
        help=(
            "Inactivity gap threshold (days) used to trim sparse trailing posts when "
            "estimating time-to-resolution."
        ),
    )
    parser.add_argument(
        "--resolution-core-share",
        type=float,
        default=0.60,
        help=(
            "Minimum cumulative share of posts that must be observed before using the "
            "first inactivity gap as the resolution boundary."
        ),
    )
    parser.add_argument(
        "--resolution-min-posts",
        type=int,
        default=5,
        help=(
            "Minimum post index floor before the first inactivity gap can be treated as "
            "resolution."
        ),
    )
    return parser.parse_args()


def parse_csv_list(raw_value: str) -> list[str]:
    return [value.strip().lower() for value in raw_value.split(",") if value.strip()]


def sql_in_clause(values: list[str]) -> tuple[str, list[str]]:
    placeholders = ",".join("?" for _ in values)
    return f"({placeholders})", values


def fetch_time_to_resolution_frames(db_connection, *, platforms: list[str], final_statuses: list[str]):
    import pandas as pd

    platform_clause, platform_params = sql_in_clause(platforms)
    status_clause, status_params = sql_in_clause(final_statuses)

    proposals_query = f"""
        SELECT
            p.proposal_number,
            p.title,
            p.status,
            p.created_date
        FROM proposals p
        WHERE lower(trim(p.status)) IN {status_clause}
    """
    proposals_df = pd.read_sql_query(proposals_query, db_connection, params=status_params)

    thread_post_query = f"""
        SELECT
            t.proposal_number,
            t.thread_pk,
            t.platform,
            po.created_at
        FROM threads t
        JOIN posts po ON po.thread_pk = t.thread_pk
        WHERE t.proposal_number IS NOT NULL
            AND t.platform IN {platform_clause}
            AND po.created_at IS NOT NULL
            AND TRIM(po.created_at) <> ''
    """
    thread_post_df = pd.read_sql_query(thread_post_query, db_connection, params=platform_params)
    return proposals_df, thread_post_df


def trim_trailing_sparse_posts(post_times, *, gap_days: float):
    import pandas as pd

    if post_times.empty:
        return None, 0
    if len(post_times) == 1:
        return post_times.iloc[0], 0

    gap_threshold = pd.Timedelta(days=float(gap_days))
    idx = len(post_times) - 1
    trimmed_count = 0
    while idx > 0:
        gap = post_times.iloc[idx] - post_times.iloc[idx - 1]
        if gap >= gap_threshold:
            idx -= 1
            trimmed_count += 1
            continue
        break
    return post_times.iloc[idx], trimmed_count


def estimate_resolution_timestamp(
    post_times,
    *,
    gap_days: float,
    core_share: float,
    min_posts: int,
):
    import math
    import pandas as pd

    if post_times.empty:
        return None, "empty", 0
    if len(post_times) == 1:
        return post_times.iloc[0], "single_post", 0

    gap_threshold = pd.Timedelta(days=float(gap_days))
    n_posts = int(len(post_times))
    core_idx = int(math.floor((n_posts - 1) * max(0.0, min(1.0, float(core_share)))))
    start_idx = max(int(min_posts) - 1, core_idx)
    start_idx = min(start_idx, n_posts - 2)

    for idx in range(max(1, start_idx + 1), n_posts):
        gap = post_times.iloc[idx] - post_times.iloc[idx - 1]
        if gap >= gap_threshold:
            return post_times.iloc[idx - 1], "core_gap", 0

    tail_ts, trimmed_tail_posts = trim_trailing_sparse_posts(post_times, gap_days=gap_days)
    return tail_ts, "tail_trim", int(trimmed_tail_posts)


def build_time_to_resolution_outputs(
    proposals_df,
    thread_post_df,
    output_dir: Path,
    *,
    resolution_gap_days: float,
    resolution_core_share: float,
    resolution_min_posts: int,
) -> dict[str, Any]:
    import matplotlib.pyplot as plt
    import pandas as pd

    if proposals_df.empty:
        raise RuntimeError("No resolved proposals found for configured final statuses.")

    if thread_post_df.empty:
        raise RuntimeError("No proposal-thread-post linkage rows found for selected platforms.")

    per_proposal_rows: list[dict[str, Any]] = []
    linked_by_proposal = {
        int(number): frame.copy()
        for number, frame in thread_post_df.groupby("proposal_number", sort=False)
    }

    proposals_total = int(len(proposals_df))
    linked_count = 0
    valid_resolution_count = 0
    skipped_missing_times = 0
    skipped_negative = 0
    proposals_with_trimmed_tail = 0
    total_trimmed_tail_posts = 0
    proposals_with_core_gap_resolution = 0

    for row in proposals_df.itertuples(index=False):
        proposal_number = int(row.proposal_number)
        linked = linked_by_proposal.get(proposal_number)
        if linked is None or linked.empty:
            continue

        linked_count += 1
        post_times = (
            pd.to_datetime(linked["created_at"], errors="coerce", utc=True)
            .dropna()
            .sort_values()
            .reset_index(drop=True)
        )
        if post_times.empty:
            skipped_missing_times += 1
            continue

        first_post_ts = post_times.iloc[0]
        raw_last_post_ts = post_times.iloc[-1]
        resolution_post_ts, resolution_method, trimmed_tail_posts = estimate_resolution_timestamp(
            post_times,
            gap_days=float(resolution_gap_days),
            core_share=float(resolution_core_share),
            min_posts=int(resolution_min_posts),
        )
        created_ts = pd.to_datetime(row.created_date, errors="coerce", utc=True)

        if pd.isna(first_post_ts) or pd.isna(resolution_post_ts):
            skipped_missing_times += 1
            continue

        raw_time_days = float((raw_last_post_ts - first_post_ts).total_seconds() / SECONDS_PER_DAY)
        time_days = float((resolution_post_ts - first_post_ts).total_seconds() / SECONDS_PER_DAY)
        if time_days < 0:
            skipped_negative += 1
            continue

        valid_resolution_count += 1
        if int(trimmed_tail_posts) > 0:
            proposals_with_trimmed_tail += 1
            total_trimmed_tail_posts += int(trimmed_tail_posts)
        if resolution_method == "core_gap":
            proposals_with_core_gap_resolution += 1
        if pd.isna(created_ts):
            year_bucket = int(first_post_ts.year)
            year_source = "first_post_year"
        else:
            year_bucket = int(created_ts.year)
            year_source = "proposal_created_year"

        platforms_present = ",".join(sorted(linked["platform"].dropna().astype(str).unique().tolist()))
        per_proposal_rows.append(
            {
                "proposal_number": proposal_number,
                "title": row.title,
                "status": row.status,
                "proposal_created_date": row.created_date,
                "year_bucket": year_bucket,
                "year_source": year_source,
                "first_post_at": first_post_ts.isoformat().replace("+00:00", "Z"),
                "resolution_post_at": resolution_post_ts.isoformat().replace("+00:00", "Z"),
                "raw_last_post_at": raw_last_post_ts.isoformat().replace("+00:00", "Z"),
                "time_to_resolution_days": time_days,
                "raw_time_span_days": raw_time_days,
                "resolution_method": resolution_method,
                "trimmed_tail_posts": int(trimmed_tail_posts),
                "thread_count": int(linked["thread_pk"].nunique()),
                "post_count": int(len(post_times)),
                "platforms_present": platforms_present,
            }
        )

    per_proposal_df = pd.DataFrame(per_proposal_rows).sort_values("proposal_number")
    if per_proposal_df.empty:
        raise RuntimeError("No valid proposal resolution rows after timestamp validation.")

    yearly_df = (
        per_proposal_df.groupby("year_bucket", as_index=False)
        .agg(
            proposal_count=("proposal_number", "count"),
            average_time_to_resolution_days=("time_to_resolution_days", "mean"),
            median_time_to_resolution_days=("time_to_resolution_days", "median"),
            p90_time_to_resolution_days=("time_to_resolution_days", lambda s: float(s.quantile(0.9))),
        )
        .sort_values("year_bucket")
    )

    per_proposal_path = output_dir / "time_to_resolution_per_proposal.csv"
    yearly_path = output_dir / "time_to_resolution_yearly.csv"
    per_proposal_df.to_csv(per_proposal_path, index=False)
    yearly_df.to_csv(yearly_path, index=False)

    plt.figure(figsize=(10, 6))
    plt.plot(
        yearly_df["year_bucket"],
        yearly_df["average_time_to_resolution_days"],
        marker="o",
        label="Average",
    )
    plt.plot(
        yearly_df["year_bucket"],
        yearly_df["median_time_to_resolution_days"],
        marker="s",
        label="Median",
    )
    plt.xlabel("Year")
    plt.ylabel("Time to Resolution (days)")
    plt.title("Governance Speed Limit: Time-to-Resolution Trend")
    plt.grid(alpha=0.25)
    plt.legend()
    plt.tight_layout()
    plt.savefig(output_dir / "time_to_resolution_trend.png", dpi=150)
    plt.close()

    summary_lines = [
        "Governance Speed Limit (Time-to-Resolution) Summary",
        f"generated_at={utc_now_iso()}",
        f"resolution_method=core_gap_then_tail_trim",
        f"resolution_gap_days={float(resolution_gap_days)}",
        f"resolution_core_share={float(resolution_core_share)}",
        f"resolution_min_posts={int(resolution_min_posts)}",
        f"resolved_proposals_total={proposals_total}",
        f"resolved_proposals_with_linked_discussion={linked_count}",
        f"resolved_proposals_with_valid_resolution={valid_resolution_count}",
        f"skipped_missing_timestamp={skipped_missing_times}",
        f"skipped_negative_duration={skipped_negative}",
        f"proposals_with_core_gap_resolution={proposals_with_core_gap_resolution}",
        f"proposals_with_trimmed_tail={proposals_with_trimmed_tail}",
        f"total_trimmed_tail_posts={total_trimmed_tail_posts}",
        f"year_min={int(yearly_df['year_bucket'].min())}",
        f"year_max={int(yearly_df['year_bucket'].max())}",
        f"output_per_proposal={per_proposal_path}",
        f"output_yearly={yearly_path}",
    ]
    (output_dir / "time_to_resolution_summary.txt").write_text(
        "\n".join(summary_lines) + "\n",
        encoding="utf-8",
    )

    return {
        "resolved_proposals_total": proposals_total,
        "resolved_with_discussion": linked_count,
        "resolved_valid_rows": valid_resolution_count,
        "skipped_missing_timestamp": skipped_missing_times,
        "skipped_negative_duration": skipped_negative,
        "proposals_with_core_gap_resolution": proposals_with_core_gap_resolution,
        "proposals_with_trimmed_tail": proposals_with_trimmed_tail,
        "total_trimmed_tail_posts": total_trimmed_tail_posts,
        "resolution_gap_days": float(resolution_gap_days),
        "resolution_core_share": float(resolution_core_share),
        "resolution_min_posts": int(resolution_min_posts),
        "year_rows": int(len(yearly_df)),
    }


def fetch_interactions_for_burstiness(db_connection, *, platforms: list[str]):
    import pandas as pd

    platform_clause, platform_params = sql_in_clause(platforms)
    query = f"""
        SELECT
            i.timestamp,
            i.platform,
            i.interaction_type,
            COALESCE(i.weight, 1) AS weight
        FROM interactions i
        WHERE i.platform IN {platform_clause}
            AND i.timestamp IS NOT NULL
            AND TRIM(i.timestamp) <> ''
    """
    return pd.read_sql_query(query, db_connection, params=platform_params)


def build_burstiness_outputs(
    interactions_df,
    output_dir: Path,
    *,
    spike_z_threshold: float,
    spike_percentile: float,
) -> dict[str, Any]:
    import matplotlib.pyplot as plt
    import numpy as np
    import pandas as pd

    if interactions_df.empty:
        raise RuntimeError("No interaction timestamps available for burstiness analysis.")

    frame = interactions_df.copy()
    frame["ts"] = pd.to_datetime(frame["timestamp"], errors="coerce", utc=True)
    frame = frame[frame["ts"].notna()].copy()
    if frame.empty:
        raise RuntimeError("All interaction timestamps failed parsing for burstiness analysis.")

    frame["weight"] = pd.to_numeric(frame["weight"], errors="coerce").fillna(1.0)

    ts_naive = frame["ts"].dt.tz_convert("UTC").dt.tz_localize(None)
    frame["week_start"] = ts_naive.dt.to_period("W-MON").dt.start_time
    frame["week_end"] = frame["week_start"] + pd.Timedelta(days=6)

    weekly_df = (
        frame.groupby(["week_start", "week_end"], as_index=False)
        .agg(
            interaction_events=("weight", "count"),
            interaction_volume=("weight", "sum"),
        )
        .sort_values("week_start")
    )

    mean_volume = float(weekly_df["interaction_volume"].mean())
    std_volume = float(weekly_df["interaction_volume"].std(ddof=0))
    if std_volume > 0:
        weekly_df["z_score"] = (weekly_df["interaction_volume"] - mean_volume) / std_volume
    else:
        weekly_df["z_score"] = 0.0

    percentile_value = float(np.percentile(weekly_df["interaction_volume"], spike_percentile))
    weekly_df["is_spike_z"] = weekly_df["z_score"] >= float(spike_z_threshold)
    weekly_df["is_spike_percentile"] = weekly_df["interaction_volume"] >= percentile_value
    weekly_df["is_spike"] = weekly_df["is_spike_z"]
    if int(weekly_df["is_spike"].sum()) == 0:
        # Fallback keeps output non-empty when z-score is flat/noisy.
        weekly_df["is_spike"] = weekly_df["is_spike_percentile"]

    weekly_path = output_dir / "weekly_interaction_volume.csv"
    weekly_df.to_csv(weekly_path, index=False)

    spikes_df = weekly_df[weekly_df["is_spike"]].copy()
    spikes_path = output_dir / "interaction_spikes.csv"
    spikes_df.to_csv(spikes_path, index=False)

    plt.figure(figsize=(12, 6))
    plt.plot(weekly_df["week_start"], weekly_df["interaction_volume"], color="#1f77b4", label="Weekly volume")
    if not spikes_df.empty:
        plt.scatter(
            spikes_df["week_start"],
            spikes_df["interaction_volume"],
            color="#d62728",
            label="Detected spike",
            zorder=3,
        )

    # Optional context markers for major events.
    event_lines = [
        ("DAO Hack", "2016-06-17"),
        ("EIP-1559 / London", "2021-08-05"),
        ("Merge", "2022-09-15"),
    ]
    for label, date_text in event_lines:
        event_ts = pd.to_datetime(date_text, utc=True, errors="coerce")
        if pd.isna(event_ts):
            continue
        event_naive = event_ts.tz_convert("UTC").tz_localize(None)
        if weekly_df["week_start"].min() <= event_naive <= weekly_df["week_start"].max():
            plt.axvline(event_naive, linestyle="--", alpha=0.4, linewidth=1.0)
            plt.text(
                event_naive,
                float(weekly_df["interaction_volume"].max()) * 0.97,
                label,
                rotation=90,
                va="top",
                ha="right",
                fontsize=8,
            )

    plt.xlabel("Week")
    plt.ylabel("Interaction Volume (sum of weights)")
    plt.title("Crisis vs Peace Governance: Weekly Interaction Burstiness")
    plt.grid(alpha=0.25)
    plt.legend()
    plt.tight_layout()
    plt.savefig(output_dir / "interaction_timeseries.png", dpi=150)
    plt.close()

    summary_lines = [
        "Crisis vs Peace Governance (Burstiness) Summary",
        f"generated_at={utc_now_iso()}",
        f"weekly_rows={len(weekly_df)}",
        f"spike_method_primary=z_score",
        f"spike_z_threshold={spike_z_threshold}",
        f"spike_percentile_reference={spike_percentile}",
        f"spike_percentile_value={percentile_value}",
        f"detected_spikes={int(weekly_df['is_spike'].sum())}",
        f"mean_weekly_volume={mean_volume}",
        f"std_weekly_volume={std_volume}",
        f"output_weekly={weekly_path}",
        f"output_spikes={spikes_path}",
    ]
    (output_dir / "burstiness_summary.txt").write_text(
        "\n".join(summary_lines) + "\n",
        encoding="utf-8",
    )

    return {
        "weekly_rows": int(len(weekly_df)),
        "detected_spikes": int(weekly_df["is_spike"].sum()),
        "spike_z_threshold": float(spike_z_threshold),
        "spike_percentile": float(spike_percentile),
        "spike_percentile_value": float(percentile_value),
    }


def main() -> None:
    args = parse_args()
    platforms = parse_csv_list(args.platforms)
    final_statuses = parse_csv_list(args.final_statuses)
    if not platforms:
        raise ValueError("No platforms provided; use --platforms with at least one value.")
    if not final_statuses:
        raise ValueError("No final statuses provided; use --final-statuses with at least one value.")

    try:
        import matplotlib.pyplot as plt  # noqa: F401
        import numpy as np  # noqa: F401
        import pandas as pd  # noqa: F401
    except ImportError as exc:
        raise RuntimeError(
            "Missing dependencies. Install requirements before running analyze_rq3_governance_dynamics.py."
        ) from exc

    db_path = resolve_db_path(args.db_path)
    output_dir = Path(args.output_dir)
    if not output_dir.is_absolute():
        output_dir = (PROJECT_ROOT / output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    db_connection = connect_ro(db_path)
    try:
        proposals_df, thread_post_df = fetch_time_to_resolution_frames(
            db_connection,
            platforms=platforms,
            final_statuses=final_statuses,
        )
        interactions_df = fetch_interactions_for_burstiness(db_connection, platforms=platforms)
    finally:
        db_connection.close()

    resolution_summary = build_time_to_resolution_outputs(
        proposals_df,
        thread_post_df,
        output_dir,
        resolution_gap_days=float(args.resolution_gap_days),
        resolution_core_share=float(args.resolution_core_share),
        resolution_min_posts=int(args.resolution_min_posts),
    )
    burstiness_summary = build_burstiness_outputs(
        interactions_df,
        output_dir,
        spike_z_threshold=float(args.spike_z_threshold),
        spike_percentile=float(args.spike_percentile),
    )

    run_summary = {
        "generated_at": utc_now_iso(),
        "db_path": str(db_path),
        "output_dir": str(output_dir),
        "platforms": platforms,
        "final_statuses": final_statuses,
        "resolution_gap_days": float(args.resolution_gap_days),
        "resolution_core_share": float(args.resolution_core_share),
        "resolution_min_posts": int(args.resolution_min_posts),
        "time_to_resolution": resolution_summary,
        "burstiness": burstiness_summary,
    }
    (output_dir / "rq3_governance_dynamics_run_summary.json").write_text(
        json.dumps(run_summary, indent=2),
        encoding="utf-8",
    )

    print(
        "[analyze_rq3_governance_dynamics] Complete. resolution_rows={r} weekly_rows={w} output_dir={o}".format(
            r=resolution_summary["resolved_valid_rows"],
            w=burstiness_summary["weekly_rows"],
            o=output_dir,
        )
    )


if __name__ == "__main__":
    main()
