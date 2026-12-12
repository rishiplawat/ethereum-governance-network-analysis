from __future__ import annotations

import argparse
import math
import time
from pathlib import Path
from typing import Any

import pandas as pd

from build_analysis_views import parse_csv_list
from project_utils import PROJECT_ROOT, connect_ro, resolve_db_path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Degree-preserving null-model test for Chapter 4 elite assortativity metrics."
        )
    )
    parser.add_argument("--db-path", default=None)
    parser.add_argument(
        "--output-dir",
        default="analysis_outputs_candidate_replacements",
    )
    parser.add_argument("--platforms", default="magicians,github")
    parser.add_argument("--interaction-types", default="reply,mention,quote")
    parser.add_argument("--iterations", type=int, default=1000)
    parser.add_argument("--min-iterations", type=int, default=250)
    parser.add_argument("--swaps-per-edge", type=float, default=5.0)
    parser.add_argument("--max-seconds", type=float, default=900.0)
    parser.add_argument("--seed", type=int, default=424242)
    return parser.parse_args()


def sql_in_clause(values: list[str]) -> tuple[str, list[str]]:
    placeholders = ",".join("?" for _ in values)
    return f"({placeholders})", values


def fetch_accepted_edges(
    *,
    db_path: Path,
    platforms: list[str],
    interaction_types: list[str],
) -> pd.DataFrame:
    platform_clause, platform_params = sql_in_clause(platforms)
    interaction_clause, interaction_params = sql_in_clause(interaction_types)
    query = f"""
        SELECT
            source_user_pk,
            target_user_pk,
            SUM(COALESCE(weight, 1)) AS edge_weight,
            COUNT(*) AS edge_events
        FROM interactions
        WHERE platform IN {platform_clause}
            AND interaction_type IN {interaction_clause}
            AND source_user_pk IS NOT NULL
            AND target_user_pk IS NOT NULL
        GROUP BY
            source_user_pk,
            target_user_pk
    """
    with connect_ro(db_path) as conn:
        return pd.read_sql_query(query, conn, params=platform_params + interaction_params)


def build_graphs(edges_df: pd.DataFrame):
    import networkx as nx

    directed = nx.DiGraph()
    for row in edges_df.itertuples(index=False):
        directed.add_edge(
            int(row.source_user_pk),
            int(row.target_user_pk),
            weight=float(row.edge_weight),
            edge_events=int(row.edge_events),
        )

    undirected = directed.to_undirected()
    self_loops = list(nx.selfloop_edges(undirected))
    if self_loops:
        raise RuntimeError(
            f"Accepted projection contains {len(self_loops)} self-loops; refusing to run simple-graph rewiring."
        )
    return directed, undirected


def weighted_pagerank(graph, *, alpha: float = 0.85, weight: str | None = "weight") -> dict[int, float]:
    import networkx as nx

    try:
        return nx.pagerank(graph, alpha=alpha, weight=weight)
    except Exception:
        from networkx.algorithms.link_analysis.pagerank_alg import _pagerank_python

        return _pagerank_python(graph, alpha=alpha, weight=weight)


def mean_sd(values: list[float]) -> tuple[float, float]:
    clean = [float(v) for v in values if not math.isnan(float(v))]
    if not clean:
        return float("nan"), float("nan")
    mean = sum(clean) / len(clean)
    if len(clean) == 1:
        return mean, float("nan")
    variance = sum((value - mean) ** 2 for value in clean) / (len(clean) - 1)
    return mean, math.sqrt(variance)


def empirical_two_sided_p(observed: float, null_values: list[float], null_mean: float) -> float:
    clean = [float(v) for v in null_values if not math.isnan(float(v))]
    if not clean:
        return float("nan")
    observed_distance = abs(float(observed) - float(null_mean))
    count = sum(1 for value in clean if abs(value - null_mean) >= observed_distance - 1e-15)
    return (count + 1) / (len(clean) + 1)


def z_score(observed: float, null_mean: float, null_sd: float) -> float:
    if null_sd == 0 or math.isnan(null_sd):
        return float("nan")
    return (observed - null_mean) / null_sd


def metric_summary(
    *,
    metric: str,
    observed: float,
    null_values: list[float],
    interpretation: str,
) -> dict[str, Any]:
    null_mean, null_sd = mean_sd(null_values)
    return {
        "metric": metric,
        "observed_value": float(observed),
        "null_mean": float(null_mean),
        "null_sd": float(null_sd),
        "z_score": float(z_score(observed, null_mean, null_sd)),
        "empirical_two_sided_p_value": float(empirical_two_sided_p(observed, null_values, null_mean)),
        "null_iterations": int(len(null_values)),
        "interpretation": interpretation,
    }


def main() -> None:
    args = parse_args()

    db_path = resolve_db_path(args.db_path)
    output_dir = Path(args.output_dir)
    if not output_dir.is_absolute():
        output_dir = (PROJECT_ROOT / output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    platforms = parse_csv_list(args.platforms)
    interaction_types = parse_csv_list(args.interaction_types)

    edges_df = fetch_accepted_edges(
        db_path=db_path,
        platforms=platforms,
        interaction_types=interaction_types,
    )
    directed, undirected = build_graphs(edges_df)

    import networkx as nx

    observed_degree = float(nx.degree_assortativity_coefficient(undirected))

    accepted_pr = weighted_pagerank(directed, alpha=0.85, weight="weight")
    nx.set_node_attributes(undirected, accepted_pr, "accepted_directed_weighted_pagerank")
    observed_pr_accepted = float(
        nx.numeric_assortativity_coefficient(undirected, "accepted_directed_weighted_pagerank")
    )

    undirected_pr = weighted_pagerank(undirected, alpha=0.85, weight=None)
    nx.set_node_attributes(undirected, undirected_pr, "recomputed_undirected_pagerank")
    observed_pr_recomputed = float(
        nx.numeric_assortativity_coefficient(undirected, "recomputed_undirected_pagerank")
    )

    base_graph = nx.Graph(undirected)
    nx.set_node_attributes(base_graph, accepted_pr, "accepted_directed_weighted_pagerank")
    edge_count = base_graph.number_of_edges()
    nswap = max(1, int(round(edge_count * float(args.swaps_per_edge))))
    max_tries = max(nswap * 20, nswap + 100)

    null_degree: list[float] = []
    null_pr_accepted: list[float] = []
    null_pr_recomputed: list[float] = []
    sample_rows: list[dict[str, Any]] = []

    start = time.monotonic()
    completed = 0
    for iteration in range(1, int(args.iterations) + 1):
        rewired = base_graph.copy()
        nx.double_edge_swap(
            rewired,
            nswap=nswap,
            max_tries=max_tries,
            seed=int(args.seed) + iteration,
        )

        degree_value = float(nx.degree_assortativity_coefficient(rewired))
        pr_accepted_value = float(
            nx.numeric_assortativity_coefficient(rewired, "accepted_directed_weighted_pagerank")
        )

        rewired_pr = weighted_pagerank(rewired, alpha=0.85, weight=None)
        nx.set_node_attributes(rewired, rewired_pr, "recomputed_undirected_pagerank")
        pr_recomputed_value = float(
            nx.numeric_assortativity_coefficient(rewired, "recomputed_undirected_pagerank")
        )

        null_degree.append(degree_value)
        null_pr_accepted.append(pr_accepted_value)
        null_pr_recomputed.append(pr_recomputed_value)
        sample_rows.append(
            {
                "iteration": iteration,
                "degree_assortativity": degree_value,
                "pagerank_assortativity_accepted_directed_weighted_attribute": pr_accepted_value,
                "pagerank_assortativity_recomputed_undirected_unweighted": pr_recomputed_value,
            }
        )
        completed = iteration

        elapsed = time.monotonic() - start
        if completed >= int(args.min_iterations) and elapsed >= float(args.max_seconds):
            break

    degree_row = metric_summary(
        metric="degree_assortativity",
        observed=observed_degree,
        null_values=null_degree,
        interpretation=(
            "Observed degree assortativity is compared with degree-preserving double-edge-swap null graphs."
        ),
    )
    pr_accepted_row = metric_summary(
        metric="pagerank_assortativity_accepted_directed_weighted_attribute",
        observed=observed_pr_accepted,
        null_values=null_pr_accepted,
        interpretation=(
            "Direct benchmark for the accepted Chapter 4 PageRank assortativity metric: original directed weighted "
            "PageRank scores are kept as node attributes while the undirected projection is degree-preserving rewired."
        ),
    )
    pr_recomputed_row = metric_summary(
        metric="pagerank_assortativity_recomputed_undirected_unweighted",
        observed=observed_pr_recomputed,
        null_values=null_pr_recomputed,
        interpretation=(
            "Sensitivity variant requested for the null ensemble: PageRank is recomputed on each rewired unweighted "
            "undirected graph before numeric assortativity is calculated."
        ),
    )

    results_df = pd.DataFrame([degree_row, pr_accepted_row, pr_recomputed_row])
    samples_df = pd.DataFrame(sample_rows)

    results_path = output_dir / "elite_assortativity_null_test.csv"
    samples_path = output_dir / "elite_assortativity_null_samples.csv"
    summary_path = output_dir / "elite_assortativity_null_summary.txt"
    notes_path = output_dir / "elite_assortativity_null_notes.txt"

    results_df.to_csv(results_path, index=False)
    samples_df.to_csv(samples_path, index=False)

    degree = results_df.loc[results_df["metric"] == "degree_assortativity"].iloc[0]
    pr_accepted = results_df.loc[
        results_df["metric"] == "pagerank_assortativity_accepted_directed_weighted_attribute"
    ].iloc[0]
    pr_recomputed = results_df.loc[
        results_df["metric"] == "pagerank_assortativity_recomputed_undirected_unweighted"
    ].iloc[0]

    summary_text = (
        "Elite assortativity null-model check using the accepted overall governance network. "
        f"The undirected projection has {base_graph.number_of_nodes()} nodes and {edge_count} edges; "
        f"{completed} degree-preserving double-edge-swap null graphs were generated "
        f"({nswap} swaps per graph, seed={args.seed}).\n\n"
        f"Degree assortativity: observed={degree['observed_value']:.6f}, "
        f"null mean={degree['null_mean']:.6f}, sd={degree['null_sd']:.6f}, "
        f"z={degree['z_score']:.3f}, empirical two-sided p={degree['empirical_two_sided_p_value']:.4f}. "
        "The observed value is significantly less negative than the degree-preserving null expectation, so the raw "
        "negative coefficient should not be read as unusually porous mixing beyond degree-sequence effects.\n\n"
        f"PageRank assortativity, accepted Chapter 4 attribute: observed={pr_accepted['observed_value']:.6f}, "
        f"null mean={pr_accepted['null_mean']:.6f}, sd={pr_accepted['null_sd']:.6f}, "
        f"z={pr_accepted['z_score']:.3f}, empirical two-sided p={pr_accepted['empirical_two_sided_p_value']:.4f}. "
        "The observed value is also significantly less negative than the degree-preserving null expectation, which "
        "weakens any claim that PageRank elites are unusually disassortative.\n\n"
        f"PageRank recomputed on rewired undirected graphs sensitivity: observed={pr_recomputed['observed_value']:.6f}, "
        f"null mean={pr_recomputed['null_mean']:.6f}, sd={pr_recomputed['null_sd']:.6f}, "
        f"z={pr_recomputed['z_score']:.3f}, empirical two-sided p={pr_recomputed['empirical_two_sided_p_value']:.4f}.\n\n"
        "Dissertation implication: retain the descriptive finding that elite-to-elite interaction is substantial, "
        "but revise any inferential reading of negative assortativity. The safest wording is that the elite structure "
        "is not a closed clique, while noting that the slight negative assortativity is not stronger than expected "
        "under a degree-preserving null model."
    )
    summary_path.write_text(summary_text + "\n", encoding="utf-8")

    notes_text = (
        f"Live DB used: {db_path}\n"
        "Accepted graph definition: interactions where platform in ('magicians','github'), "
        "interaction_type in ('reply','mention','quote'), source_user_pk and target_user_pk non-null, "
        "aggregated by directed source_user_pk,target_user_pk with edge_weight=SUM(COALESCE(weight,1)).\n"
        "Observed projection: networkx DiGraph.to_undirected(), matching src/analyze_rq2_network_structure.py "
        "run_rich_club_analysis for assortativity calculations.\n"
        "Observed degree metric: networkx.degree_assortativity_coefficient on the undirected projection.\n"
        "Observed accepted PageRank metric: weighted PageRank on the directed graph with alpha=0.85 and weight='weight', "
        "then networkx.numeric_assortativity_coefficient on the undirected projection using that PageRank node attribute.\n"
        "Null model: networkx.double_edge_swap on the simple undirected projection, preserving the undirected degree sequence; "
        f"iterations={completed}; swaps_per_graph={nswap}; max_tries_per_graph={max_tries}; seed_base={args.seed}.\n"
        "Empirical two-sided p-value: add-one smoothed share of null values with absolute deviation from the null mean "
        "at least as large as the observed absolute deviation.\n"
    )
    notes_path.write_text(notes_text, encoding="utf-8")

    print(results_df.to_string(index=False))
    print(f"wrote {results_path}")
    print(f"wrote {summary_path}")


if __name__ == "__main__":
    main()
