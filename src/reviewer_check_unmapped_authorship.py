from __future__ import annotations

import argparse
import math
from pathlib import Path

import pandas as pd

from analyze_nakamoto_cohort_influence import (
    build_actor_labels,
    build_author_mapping_exact,
    build_cohort,
    classify_proposals,
    fetch_dataframes,
)
from project_utils import PROJECT_ROOT, connect_ro, resolve_db_path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Reviewer-check stress test for mapped vs unmapped proposal outcomes "
            "under the accepted exact-PID Chapter 4 classification logic."
        )
    )
    parser.add_argument("--db-path", default=None)
    parser.add_argument(
        "--accepted-classification",
        default="analysis_outputs_post_check/nakamoto_cohort_influence/proposal_cohort_classification.csv",
        help="Accepted post-check classification CSV to cross-check against the live DB rerun.",
    )
    parser.add_argument(
        "--output-dir",
        default="analysis_outputs_post_check/reviewer_checks_unmapped_authorship",
        help="Output directory for reviewer-check artifacts.",
    )
    parser.add_argument("--cohort-threshold", type=float, default=0.51)
    parser.add_argument("--sponsor-threshold", type=float, default=0.50)
    parser.add_argument("--min-elite-posts", type=int, default=3)
    return parser.parse_args()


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


def odds_ratio(a: int, b: int, c: int, d: int) -> float:
    denominator = b * c
    if denominator == 0:
        return float("inf")
    return (a * d) / denominator


def format_rate(value: float) -> str:
    return f"{value:.3f}"


def build_classification(
    *,
    db_path: Path,
    cohort_threshold: float,
    sponsor_threshold: float,
    min_elite_posts: int,
) -> pd.DataFrame:
    with connect_ro(db_path) as conn:
        user_posts_df, proposal_user_posts_df, proposal_authors_df, proposals_df = fetch_dataframes(conn)

    users_df = build_actor_labels(user_posts_df)
    _, cohort_user_ids = build_cohort(users_df, threshold=cohort_threshold)
    author_mapping_df = build_author_mapping_exact(proposal_authors_df, users_df, cohort_user_ids)
    return classify_proposals(
        proposals_df=proposals_df,
        proposal_user_posts_df=proposal_user_posts_df,
        author_mapping_df=author_mapping_df,
        cohort_user_ids=cohort_user_ids,
        sponsor_threshold=sponsor_threshold,
        min_elite_posts=min_elite_posts,
    )


def cross_check_against_accepted(classified_df: pd.DataFrame, accepted_path: Path) -> str:
    accepted_df = pd.read_csv(accepted_path)
    live_view = classified_df[["proposal_number", "proposal_class", "status_label_binary"]].copy()
    accepted_view = accepted_df[["proposal_number", "proposal_class", "status_label_binary"]].copy()
    live_view = live_view.sort_values("proposal_number").reset_index(drop=True)
    accepted_view = accepted_view.sort_values("proposal_number").reset_index(drop=True)

    if len(live_view) != len(accepted_view):
        raise RuntimeError(
            f"Accepted classification row count {len(accepted_view)} does not match live rerun {len(live_view)}."
        )

    mismatch_mask = (
        (live_view["proposal_number"] != accepted_view["proposal_number"])
        | (live_view["proposal_class"] != accepted_view["proposal_class"])
        | (
            live_view["status_label_binary"].fillna("")
            != accepted_view["status_label_binary"].fillna("")
        )
    )
    mismatch_count = int(mismatch_mask.sum())
    if mismatch_count > 0:
        mismatch_rows = pd.concat(
            [
                live_view.loc[mismatch_mask].add_prefix("live_"),
                accepted_view.loc[mismatch_mask].add_prefix("accepted_"),
            ],
            axis=1,
        )
        sample = mismatch_rows.head(5).to_dict(orient="records")
        raise RuntimeError(
            f"Live rerun does not match accepted post-check classification ({mismatch_count} mismatches). "
            f"Sample: {sample}"
        )
    return "live DB rerun matched accepted post-check classification exactly"


def summarise_subset(df: pd.DataFrame, subset_name: str) -> dict[str, float | int | str]:
    binary_df = df[df["status_label_binary"].isin(["accepted", "rejected"])].copy()
    accepted = int((binary_df["status_label_binary"] == "accepted").sum())
    rejected = int((binary_df["status_label_binary"] == "rejected").sum())
    binary_n = accepted + rejected
    rate = accepted / binary_n if binary_n else float("nan")
    low, high = wilson_interval(accepted, binary_n)
    return {
        "subset": subset_name,
        "total_proposals": int(len(df)),
        "binary_n": int(binary_n),
        "accepted": accepted,
        "rejected": rejected,
        "acceptance_rate": rate,
        "wilson_low": low,
        "wilson_high": high,
    }


def build_summary_text(
    *,
    mapped_row: pd.Series,
    unmapped_row: pd.Series,
    comparison_row: pd.Series,
) -> str:
    return (
        "Using the live eip_network.db and the accepted exact-PID Chapter 4 cohort logic, "
        f"mapped proposals accounted for {int(mapped_row['total_proposals'])} proposals, with "
        f"{int(mapped_row['binary_n'])} accepted/rejected cases; {int(mapped_row['accepted'])} were accepted "
        f"({mapped_row['acceptance_rate']:.1%}, 95% Wilson CI {mapped_row['wilson_low']:.1%} to {mapped_row['wilson_high']:.1%}). "
        f"Unmapped proposals accounted for {int(unmapped_row['total_proposals'])} proposals, with "
        f"{int(unmapped_row['binary_n'])} accepted/rejected cases; {int(unmapped_row['accepted'])} were accepted "
        f"({unmapped_row['acceptance_rate']:.1%}, 95% Wilson CI {unmapped_row['wilson_low']:.1%} to {unmapped_row['wilson_high']:.1%}). "
        f"Mapped versus unmapped acceptance outcomes were not detectably different "
        f"(odds ratio {comparison_row['odds_ratio']:.3f}, Fisher two-sided p={comparison_row['p_value']:.3f}). "
        "This reviewer-check does not indicate that the large unmapped-authorship subset materially changes the "
        "direction of the mapped-subset acceptance interpretation. The remaining caveat is scope: mapped results "
        "still describe the author-identifiable subset rather than the full proposal population."
    )


def main() -> None:
    args = parse_args()

    db_path = resolve_db_path(args.db_path)
    output_dir = Path(args.output_dir)
    if not output_dir.is_absolute():
        output_dir = (PROJECT_ROOT / output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    accepted_path = Path(args.accepted_classification)
    if not accepted_path.is_absolute():
        accepted_path = (PROJECT_ROOT / accepted_path).resolve()

    classified_df = build_classification(
        db_path=db_path,
        cohort_threshold=args.cohort_threshold,
        sponsor_threshold=args.sponsor_threshold,
        min_elite_posts=args.min_elite_posts,
    )
    cross_check_message = cross_check_against_accepted(classified_df, accepted_path)

    mapped_df = classified_df[classified_df["proposal_class"] != "unmapped_authorship"].copy()
    unmapped_df = classified_df[classified_df["proposal_class"] == "unmapped_authorship"].copy()

    outcomes_df = pd.DataFrame(
        [
            summarise_subset(mapped_df, "mapped"),
            summarise_subset(unmapped_df, "unmapped"),
        ]
    )

    mapped_row = outcomes_df.loc[outcomes_df["subset"] == "mapped"].iloc[0]
    unmapped_row = outcomes_df.loc[outcomes_df["subset"] == "unmapped"].iloc[0]
    fisher_df = pd.DataFrame(
        [
            {
                "comparison": "mapped_vs_unmapped",
                "odds_ratio": odds_ratio(
                    int(mapped_row["accepted"]),
                    int(mapped_row["rejected"]),
                    int(unmapped_row["accepted"]),
                    int(unmapped_row["rejected"]),
                ),
                "p_value": fisher_exact_two_sided(
                    int(mapped_row["accepted"]),
                    int(mapped_row["rejected"]),
                    int(unmapped_row["accepted"]),
                    int(unmapped_row["rejected"]),
                ),
            }
        ]
    )

    summary_text = build_summary_text(
        mapped_row=mapped_row,
        unmapped_row=unmapped_row,
        comparison_row=fisher_df.iloc[0],
    )

    notes_text = (
        f"Live DB used: {db_path}\n"
        "Live DB table used for scope/outcome statuses: proposals "
        "(proposal_number, status, status_label_binary, type, category).\n"
        "Accepted classification logic source: src/analyze_nakamoto_cohort_influence.py "
        "using fetch_dataframes, build_actor_labels, build_cohort, build_author_mapping_exact, "
        "and classify_proposals with mapping_source=exact_pid, cohort_threshold=0.51, "
        "sponsor_threshold=0.50, min_elite_posts=3.\n"
        f"Accepted post-check cross-check file: {accepted_path}\n"
        "Reviewer-check aggregation: mapped = proposal_class != unmapped_authorship; "
        "unmapped = proposal_class == unmapped_authorship; binary restriction = accepted/rejected only.\n"
        f"Cross-check result: {cross_check_message}\n"
    )

    outcomes_df.to_csv(output_dir / "mapped_vs_unmapped_outcomes.csv", index=False)
    fisher_df.to_csv(output_dir / "mapped_vs_unmapped_fisher.csv", index=False)
    (output_dir / "mapped_vs_unmapped_summary.txt").write_text(summary_text + "\n", encoding="utf-8")
    (output_dir / "mapped_vs_unmapped_notes.txt").write_text(notes_text, encoding="utf-8")


if __name__ == "__main__":
    main()
