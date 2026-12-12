from __future__ import annotations

import argparse
import json
import math
import re
import time
from pathlib import Path
from typing import Any, Optional

from project_utils import PROJECT_ROOT, connect_ro, resolve_db_path, utc_now_iso


RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
CODE_BLOCK_RE = re.compile(r"```[\s\S]*?```")
WORD_RE = re.compile(r"\b[\w'-]+\b")
INLINE_MATH_RE = re.compile(r"(?<!\$)\$[^$\n]+\$(?!\$)")
BLOCK_MATH_RE = re.compile(r"\$\$[\s\S]*?\$\$")
LATEX_CMD_RE = re.compile(r"\\(frac|sum|int|sqrt|alpha|beta|gamma|theta|lambda|mu|sigma|pi)\b")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Analyze bikeshedding effect: proposal complexity versus participation."
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="Path to SQLite database (default: project root eip_network.db or EIP_DB_PATH env var).",
    )
    parser.add_argument(
        "--output-dir",
        default="analysis_outputs/bikeshedding_effect",
        help="Output directory for bikeshedding analysis artifacts.",
    )
    parser.add_argument(
        "--max-proposals",
        type=int,
        default=None,
        help="Optional limit for number of proposals to analyze.",
    )
    parser.add_argument(
        "--no-fetch-proposal-content",
        action="store_true",
        help="Disable remote fetch; use local files then title fallback.",
    )
    parser.add_argument(
        "--seed-cache-dir",
        default=None,
        help=(
            "Optional directory containing previously cached proposal text files "
            "(named <proposal_number>.txt). Missing local cache entries will be "
            "seeded from here before attempting local/remote fetch."
        ),
    )
    parser.add_argument(
        "--timeout-seconds",
        type=float,
        default=15.0,
        help="HTTP timeout in seconds for remote proposal content fetch.",
    )
    parser.add_argument(
        "--max-retries",
        type=int,
        default=3,
        help="Maximum retries per remote request.",
    )
    return parser.parse_args()


def proposal_group(category: Optional[str], proposal_type: Optional[str], repo_source: Optional[str]) -> str:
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


def fetch_participation_rows(db_connection, max_proposals: Optional[int] = None):
    import pandas as pd

    query = """
        SELECT
            p.proposal_number,
            p.title,
            p.type,
            p.category,
            p.repo_source,
            COUNT(DISTINCT po.user_pk) AS number_of_unique_participants,
            COUNT(po.post_pk) AS total_posts
        FROM proposals p
        JOIN threads t ON t.proposal_number = p.proposal_number
        JOIN posts po ON po.thread_pk = t.thread_pk
        WHERE po.user_pk IS NOT NULL
        GROUP BY
            p.proposal_number,
            p.title,
            p.type,
            p.category,
            p.repo_source
        ORDER BY p.proposal_number
    """
    if max_proposals is not None:
        query += " LIMIT ?"
        return pd.read_sql_query(query, db_connection, params=(max_proposals,))
    return pd.read_sql_query(query, db_connection)


def local_proposal_candidates(proposal_number: int, repo_source: Optional[str]) -> list[Path]:
    number = int(proposal_number)
    eip_candidates = [
        PROJECT_ROOT / "EIPs" / "EIPS" / f"eip-{number}.md",
        PROJECT_ROOT / "EIPS" / f"eip-{number}.md",
    ]
    erc_candidates = [
        PROJECT_ROOT / "ercs" / "ERCS" / f"erc-{number}.md",
        PROJECT_ROOT / "ERCS" / f"erc-{number}.md",
    ]
    source_norm = (repo_source or "").strip().lower()
    if source_norm == "erc":
        return erc_candidates + eip_candidates
    return eip_candidates + erc_candidates


def remote_proposal_urls(proposal_number: int, repo_source: Optional[str]) -> list[str]:
    number = int(proposal_number)
    eip_urls = [
        f"https://raw.githubusercontent.com/ethereum/EIPs/master/EIPS/eip-{number}.md",
        f"https://eips.ethereum.org/EIPS/eip-{number}",
    ]
    erc_urls = [
        f"https://raw.githubusercontent.com/ethereum/EIPs/master/ERCS/erc-{number}.md",
        f"https://eips.ethereum.org/ERCS/erc-{number}",
    ]
    source_norm = (repo_source or "").strip().lower()
    if source_norm == "erc":
        return erc_urls + eip_urls
    return eip_urls + erc_urls


def fetch_text_with_retries(
    session: Any,
    *,
    url: str,
    timeout_seconds: float,
    max_retries: int,
) -> tuple[Optional[str], Optional[int]]:
    import requests

    for attempt in range(1, max_retries + 1):
        try:
            response = session.get(url, timeout=timeout_seconds)
        except requests.RequestException:
            response = None
        else:
            status_code = response.status_code
            if status_code == 200:
                return response.text, status_code
            if status_code == 404:
                return None, status_code
            if status_code not in RETRYABLE_STATUS_CODES:
                return None, status_code

        if attempt < max_retries:
            time.sleep(min(8.0, 2.0 ** (attempt - 1)))

    return None, None


def load_or_fetch_proposal_text(
    *,
    proposal_number: int,
    repo_source: Optional[str],
    title: str,
    cache_dir: Path,
    seed_cache_dir: Optional[Path],
    enable_fetch: bool,
    timeout_seconds: float,
    max_retries: int,
    session: Any,
) -> tuple[str, str]:
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_path = cache_dir / f"{proposal_number}.txt"
    if cache_path.exists():
        return cache_path.read_text(encoding="utf-8", errors="ignore"), "cache"

    if seed_cache_dir is not None:
        seed_path = seed_cache_dir / f"{proposal_number}.txt"
        if seed_path.exists():
            text = seed_path.read_text(encoding="utf-8", errors="ignore")
            cache_path.write_text(text, encoding="utf-8")
            return text, "seed_cache"

    for candidate in local_proposal_candidates(proposal_number, repo_source):
        if candidate.exists():
            text = candidate.read_text(encoding="utf-8", errors="ignore")
            cache_path.write_text(text, encoding="utf-8")
            return text, "local_file"

    if enable_fetch:
        for url in remote_proposal_urls(proposal_number, repo_source):
            fetched_text, status_code = fetch_text_with_retries(
                session,
                url=url,
                timeout_seconds=timeout_seconds,
                max_retries=max_retries,
            )
            if fetched_text:
                cache_path.write_text(fetched_text, encoding="utf-8")
                source = "remote_raw" if "raw.githubusercontent.com" in url else "remote_rendered"
                return fetched_text, source
            if status_code == 404:
                continue

    fallback = title or ""
    cache_path.write_text(fallback, encoding="utf-8")
    return fallback, "title_fallback"


def compute_complexity_metrics(text: str) -> dict[str, float]:
    normalized_text = text or ""
    word_count = len(WORD_RE.findall(normalized_text))
    number_of_code_blocks = len(CODE_BLOCK_RE.findall(normalized_text))
    number_of_math_expressions = (
        len(INLINE_MATH_RE.findall(normalized_text))
        + len(BLOCK_MATH_RE.findall(normalized_text))
        + len(LATEX_CMD_RE.findall(normalized_text))
    )
    complexity_score = (
        math.log1p(max(word_count, 0))
        + (1.5 * number_of_code_blocks)
        + (1.0 * number_of_math_expressions)
    )
    return {
        "word_count": float(word_count),
        "number_of_code_blocks": float(number_of_code_blocks),
        "number_of_math_expressions": float(number_of_math_expressions),
        "complexity_score": float(complexity_score),
    }


def correlation_rows(dataframe, *, x_columns: list[str], y_columns: list[str], scope_label: str):
    rows: list[dict[str, Any]] = []
    for x_col in x_columns:
        for y_col in y_columns:
            subset = dataframe[[x_col, y_col]].dropna()
            if len(subset) < 3:
                pearson = float("nan")
                spearman = float("nan")
            else:
                x_unique = int(subset[x_col].nunique(dropna=True))
                y_unique = int(subset[y_col].nunique(dropna=True))
                if x_unique < 2 or y_unique < 2:
                    pearson = float("nan")
                    spearman = float("nan")
                else:
                    pearson = float(subset[x_col].corr(subset[y_col], method="pearson"))
                    # Avoid SciPy dependency for Spearman (rank then Pearson).
                    ranked_x = subset[x_col].rank(method="average")
                    ranked_y = subset[y_col].rank(method="average")
                    spearman = float(ranked_x.corr(ranked_y, method="pearson"))
            rows.append(
                {
                    "scope": scope_label,
                    "complexity_metric": x_col,
                    "participation_metric": y_col,
                    "n": int(len(subset)),
                    "pearson_correlation": pearson,
                    "spearman_correlation": spearman,
                }
            )
    return rows


def save_plots(dataframe, output_dir: Path) -> None:
    import matplotlib.pyplot as plt

    if dataframe.empty:
        return

    color_map = {"Core": "#1f77b4", "ERC": "#ff7f0e", "Meta": "#2ca02c", "Other": "#7f7f7f"}
    colors = [color_map.get(value, "#7f7f7f") for value in dataframe["proposal_group"]]

    plt.figure(figsize=(9, 6))
    plt.scatter(dataframe["complexity_score"], dataframe["number_of_unique_participants"], c=colors, alpha=0.65)
    plt.xlabel("Complexity Score")
    plt.ylabel("Unique Participants")
    plt.title("Bikeshedding Test: Complexity vs Unique Participants")
    plt.grid(alpha=0.2)
    plt.tight_layout()
    plt.savefig(output_dir / "complexity_vs_unique_participants.png", dpi=150)
    plt.close()

    plt.figure(figsize=(9, 6))
    plt.scatter(dataframe["complexity_score"], dataframe["total_posts"], c=colors, alpha=0.65)
    plt.xlabel("Complexity Score")
    plt.ylabel("Total Posts")
    plt.title("Bikeshedding Test: Complexity vs Total Posts")
    plt.grid(alpha=0.2)
    plt.tight_layout()
    plt.savefig(output_dir / "complexity_vs_total_posts.png", dpi=150)
    plt.close()

    grouped = dataframe[dataframe["proposal_group"].isin(["Core", "ERC", "Meta"])]
    if not grouped.empty:
        plot_data = [grouped[grouped["proposal_group"] == group]["number_of_unique_participants"] for group in ["Core", "ERC", "Meta"]]
        plt.figure(figsize=(8, 6))
        plt.boxplot(plot_data, tick_labels=["Core", "ERC", "Meta"])
        plt.ylabel("Unique Participants")
        plt.title("Participation by Proposal Group")
        plt.grid(alpha=0.2)
        plt.tight_layout()
        plt.savefig(output_dir / "participants_by_proposal_group_boxplot.png", dpi=150)
        plt.close()


def main() -> None:
    args = parse_args()

    try:
        import pandas as pd  # noqa: F401
        import requests  # noqa: F401
    except ImportError as exc:
        raise RuntimeError(
            "Missing dependencies. Install requirements before running analyze_bikeshedding_effect.py."
        ) from exc

    db_path = resolve_db_path(args.db_path)
    output_dir = Path(args.output_dir)
    if not output_dir.is_absolute():
        output_dir = (PROJECT_ROOT / output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = output_dir / "_proposal_cache"
    seed_cache_dir = None
    if args.seed_cache_dir:
        seed_cache_dir = Path(args.seed_cache_dir)
        if not seed_cache_dir.is_absolute():
            seed_cache_dir = (PROJECT_ROOT / seed_cache_dir).resolve()

    db_connection = connect_ro(db_path)
    try:
        proposals_df = fetch_participation_rows(db_connection, max_proposals=args.max_proposals)
    finally:
        db_connection.close()

    if proposals_df.empty:
        raise RuntimeError("No proposal-participation rows found for bikeshedding analysis.")

    import pandas as pd
    import requests

    session = requests.Session()
    session.headers.update({"User-Agent": "EIP-Governance-Research-Analysis/1.0"})

    enriched_rows: list[dict[str, Any]] = []
    for row in proposals_df.itertuples(index=False):
        proposal_number = int(row.proposal_number)
        title = row.title or ""
        text, content_source = load_or_fetch_proposal_text(
            proposal_number=proposal_number,
            repo_source=row.repo_source,
            title=title,
            cache_dir=cache_dir,
            seed_cache_dir=seed_cache_dir,
            enable_fetch=not args.no_fetch_proposal_content,
            timeout_seconds=args.timeout_seconds,
            max_retries=args.max_retries,
            session=session,
        )
        complexity = compute_complexity_metrics(text)
        enriched_rows.append(
            {
                "proposal_number": proposal_number,
                "title": title,
                "type": row.type,
                "category": row.category,
                "repo_source": row.repo_source,
                "proposal_group": proposal_group(row.category, row.type, row.repo_source),
                "number_of_unique_participants": int(row.number_of_unique_participants),
                "total_posts": int(row.total_posts),
                "complexity_content_source": content_source,
                **complexity,
            }
        )

    metrics_df = pd.DataFrame(enriched_rows).sort_values("proposal_number")
    metrics_df.to_csv(output_dir / "bikeshedding_proposal_metrics.csv", index=False)

    x_columns = [
        "word_count",
        "number_of_code_blocks",
        "number_of_math_expressions",
        "complexity_score",
    ]
    y_columns = [
        "number_of_unique_participants",
        "total_posts",
    ]

    overall_corr = pd.DataFrame(
        correlation_rows(metrics_df, x_columns=x_columns, y_columns=y_columns, scope_label="overall")
    )
    overall_corr.to_csv(output_dir / "bikeshedding_correlations_overall.csv", index=False)

    grouped_corr_rows: list[dict[str, Any]] = []
    for group_name in ["Core", "ERC", "Meta", "Other"]:
        group_df = metrics_df[metrics_df["proposal_group"] == group_name]
        grouped_corr_rows.extend(
            correlation_rows(group_df, x_columns=x_columns, y_columns=y_columns, scope_label=group_name)
        )
    grouped_corr_df = pd.DataFrame(grouped_corr_rows)
    grouped_corr_df.to_csv(output_dir / "bikeshedding_correlations_by_group.csv", index=False)

    summary_df = (
        metrics_df.groupby("proposal_group", as_index=False)
        .agg(
            proposals=("proposal_number", "count"),
            avg_word_count=("word_count", "mean"),
            avg_code_blocks=("number_of_code_blocks", "mean"),
            avg_math_expressions=("number_of_math_expressions", "mean"),
            avg_complexity_score=("complexity_score", "mean"),
            avg_unique_participants=("number_of_unique_participants", "mean"),
            avg_total_posts=("total_posts", "mean"),
            median_unique_participants=("number_of_unique_participants", "median"),
            median_total_posts=("total_posts", "median"),
        )
        .sort_values("proposals", ascending=False)
    )
    summary_df.to_csv(output_dir / "bikeshedding_group_summary.csv", index=False)

    content_source_counts = (
        metrics_df["complexity_content_source"].value_counts().rename_axis("complexity_content_source").reset_index(name="count")
    )
    content_source_counts.to_csv(output_dir / "bikeshedding_content_source_coverage.csv", index=False)

    save_plots(metrics_df, output_dir)

    summary_payload = {
        "generated_at": utc_now_iso(),
        "db_path": str(db_path),
        "output_dir": str(output_dir),
        "seed_cache_dir": str(seed_cache_dir) if seed_cache_dir is not None else None,
        "proposal_rows": int(len(metrics_df)),
        "groups_present": sorted(metrics_df["proposal_group"].dropna().unique().tolist()),
        "content_sources": content_source_counts.to_dict(orient="records"),
    }
    (output_dir / "bikeshedding_run_summary.json").write_text(
        json.dumps(summary_payload, indent=2),
        encoding="utf-8",
    )

    print(f"[analyze_bikeshedding_effect] Complete. proposals={len(metrics_df)} output_dir={output_dir}")


if __name__ == "__main__":
    main()
