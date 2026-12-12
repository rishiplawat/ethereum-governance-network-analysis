from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any, Optional

from project_utils import (
    PROJECT_ROOT,
    actor_label_from_pid,
    connect_ro,
    resolve_db_path,
    utc_now_iso,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run advanced RQ2 analyses: rich-club, cross-domain oligarchy, and authorship-discussion overlap."
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="Path to SQLite DB (default: project root eip_network.db or EIP_DB_PATH env var).",
    )
    parser.add_argument(
        "--output-dir",
        default="analysis_outputs",
        help="Output directory for generated artifacts.",
    )
    parser.add_argument(
        "--platforms",
        default="magicians,github",
        help="Comma-separated platforms to include.",
    )
    parser.add_argument(
        "--rich-club-top-n",
        type=int,
        default=40,
        help="Top-N actors by PageRank for rich-club analysis.",
    )
    parser.add_argument(
        "--domain-top-n",
        type=int,
        default=30,
        help="Top-N actors per domain for cross-domain overlap analysis.",
    )
    parser.add_argument(
        "--overlap-top-n",
        type=int,
        default=50,
        help="Top-N for authorship vs discussion overlap.",
    )
    return parser.parse_args()


def parse_csv_list(raw_value: str) -> list[str]:
    return [value.strip().lower() for value in raw_value.split(",") if value.strip()]


def sql_in_clause(values: list[str]) -> tuple[str, list[str]]:
    placeholders = ",".join("?" for _ in values)
    return f"({placeholders})", values


def safe_divide(numerator: float, denominator: float) -> float:
    if denominator == 0:
        return float("nan")
    return float(numerator / denominator)


def domain_from_category_type(category: Optional[str], proposal_type: Optional[str]) -> Optional[str]:
    category_norm = (category or "").strip().lower()
    type_norm = (proposal_type or "").strip().lower()
    if category_norm == "core":
        return "Core"
    if category_norm == "erc":
        return "ERC"
    if category_norm == "meta" or type_norm == "meta":
        return "Meta"
    return None


def fetch_users(db_connection, *, platforms: list[str]):
    import pandas as pd

    platform_clause, platform_params = sql_in_clause(platforms)
    query = f"""
        SELECT
            user_pk,
            platform,
            username_pid
        FROM users
        WHERE platform IN {platform_clause}
    """
    return pd.read_sql_query(query, db_connection, params=platform_params)


def fetch_global_edges(db_connection, *, platforms: list[str]):
    import pandas as pd

    platform_clause, platform_params = sql_in_clause(platforms)
    query = f"""
        SELECT
            source_user_pk,
            target_user_pk,
            SUM(COALESCE(weight, 1)) AS edge_weight,
            COUNT(*) AS edge_events
        FROM interactions
        WHERE platform IN {platform_clause}
            AND source_user_pk IS NOT NULL
            AND target_user_pk IS NOT NULL
        GROUP BY
            source_user_pk,
            target_user_pk
    """
    return pd.read_sql_query(query, db_connection, params=platform_params)


def fetch_domain_edges(db_connection, *, platforms: list[str]):
    import pandas as pd

    platform_clause, platform_params = sql_in_clause(platforms)
    query = f"""
        SELECT
            i.source_user_pk,
            i.target_user_pk,
            COALESCE(i.weight, 1) AS edge_weight,
            p.category,
            p.type
        FROM interactions i
        JOIN threads t ON t.thread_pk = i.thread_pk
        LEFT JOIN proposals p ON p.proposal_number = t.proposal_number
        WHERE i.platform IN {platform_clause}
            AND i.source_user_pk IS NOT NULL
            AND i.target_user_pk IS NOT NULL
            AND t.proposal_number IS NOT NULL
    """
    return pd.read_sql_query(query, db_connection, params=platform_params)


def fetch_authors(db_connection):
    import pandas as pd

    query = """
        SELECT
            proposal_number,
            author_name_norm,
            author_name_raw
        FROM proposal_authors
    """
    raw_df = pd.read_sql_query(query, db_connection)
    if raw_df.empty:
        return raw_df
    author_seed = raw_df["author_name_norm"].fillna(raw_df["author_name_raw"]).astype(str).str.strip()
    raw_df["author_pid"] = author_seed
    raw_df = raw_df[raw_df["author_pid"].str.startswith("usr_", na=False)].copy()
    if raw_df.empty:
        return raw_df
    grouped = (
        raw_df.groupby("author_pid", as_index=False)
        .agg(
            author_rows=("proposal_number", "count"),
            proposals_authored_count=("proposal_number", "nunique"),
        )
        .sort_values(["proposals_authored_count", "author_rows", "author_pid"], ascending=[False, False, True])
    )
    return grouped


def add_actor_labels(users_df):
    users = users_df.copy()
    labels: list[str] = []
    for row in users.itertuples(index=False):
        labels.append(
            actor_label_from_pid(
                username_pid=row.username_pid,
                user_pk=row.user_pk,
            )
        )
    users["actor_label"] = labels
    return users


def build_graph_from_edges(edges_df):
    import networkx as nx

    graph = nx.DiGraph()
    for row in edges_df.itertuples(index=False):
        graph.add_edge(
            int(row.source_user_pk),
            int(row.target_user_pk),
            weight=float(row.edge_weight),
            edge_events=int(row.edge_events) if hasattr(row, "edge_events") else 1,
        )
    return graph


def compute_weighted_pagerank(graph):
    import networkx as nx

    if graph.number_of_nodes() == 0:
        return {}
    try:
        return nx.pagerank(graph, weight="weight")
    except Exception:
        from networkx.algorithms.link_analysis.pagerank_alg import _pagerank_python

        return _pagerank_python(graph, weight="weight")


def pagerank_table_from_graph(graph, users_df):
    import pandas as pd

    pagerank = compute_weighted_pagerank(graph)
    rows: list[dict[str, Any]] = []
    user_map = users_df.set_index("user_pk").to_dict(orient="index") if not users_df.empty else {}
    ranked = sorted(pagerank.items(), key=lambda item: item[1], reverse=True)
    for rank, (user_pk, score) in enumerate(ranked, start=1):
        meta = user_map.get(int(user_pk), {})
        rows.append(
            {
                "rank": int(rank),
                "user_pk": int(user_pk),
                "platform": meta.get("platform"),
                "username_pid": meta.get("username_pid"),
                "actor_label": meta.get(
                    "actor_label",
                    actor_label_from_pid(username_pid=None, user_pk=int(user_pk)),
                ),
                "pagerank_score": float(score),
            }
        )
    return pd.DataFrame(rows)


def run_rich_club_analysis(
    *,
    edges_df,
    users_df,
    output_dir: Path,
    top_n: int,
) -> dict[str, Any]:
    import matplotlib.pyplot as plt
    import networkx as nx
    import pandas as pd

    if edges_df.empty:
        raise RuntimeError("No edges available for rich-club analysis.")

    graph = build_graph_from_edges(edges_df)
    pagerank_df = pagerank_table_from_graph(graph, users_df)
    top_df = pagerank_df.head(int(top_n)).copy()
    top_set = set(top_df["user_pk"].astype(int).tolist())

    # Degree assortativity over undirected projection.
    undirected = graph.to_undirected()
    try:
        degree_assortativity = float(nx.degree_assortativity_coefficient(undirected))
    except Exception:
        degree_assortativity = float("nan")

    # Numeric assortativity over PageRank attribute (undirected projection).
    pr_attr = {int(row.user_pk): float(row.pagerank_score) for row in pagerank_df.itertuples(index=False)}
    nx.set_node_attributes(undirected, pr_attr, "pagerank")
    try:
        pagerank_assortativity = float(nx.numeric_assortativity_coefficient(undirected, "pagerank"))
    except Exception:
        pagerank_assortativity = float("nan")

    elite_edges = edges_df[edges_df["source_user_pk"].isin(top_set)].copy()
    elite_edges["target_group"] = elite_edges["target_user_pk"].map(
        lambda user_pk: "top40_target" if int(user_pk) in top_set else "non_top40_target"
    )
    elite_summary = (
        elite_edges.groupby("target_group", as_index=False)
        .agg(
            edge_count=("edge_events", "sum"),
            edge_weight_sum=("edge_weight", "sum"),
        )
        .sort_values("target_group")
    )

    total_weight = float(elite_summary["edge_weight_sum"].sum())
    total_edges = float(elite_summary["edge_count"].sum())
    top40_weight = float(
        elite_summary.loc[elite_summary["target_group"] == "top40_target", "edge_weight_sum"].sum()
    )
    top40_edges = float(
        elite_summary.loc[elite_summary["target_group"] == "top40_target", "edge_count"].sum()
    )

    interactions_df = elite_edges.merge(
        users_df[["user_pk", "actor_label"]].rename(columns={"user_pk": "source_user_pk", "actor_label": "source_actor"}),
        on="source_user_pk",
        how="left",
    ).merge(
        users_df[["user_pk", "actor_label"]].rename(columns={"user_pk": "target_user_pk", "actor_label": "target_actor"}),
        on="target_user_pk",
        how="left",
    )
    interactions_df = interactions_df.sort_values(["edge_weight", "edge_events"], ascending=False)
    interactions_df.to_csv(output_dir / "rich_club_interactions.csv", index=False)

    (output_dir / "rich_club_assortativity.txt").write_text(
        "\n".join(
            [
                "Rich-Club Assortativity Metrics",
                f"generated_at={utc_now_iso()}",
                f"top_n={int(top_n)}",
                f"degree_assortativity={degree_assortativity}",
                f"pagerank_assortativity={pagerank_assortativity}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    summary_lines = [
        "Rich-Club Interaction Summary",
        f"generated_at={utc_now_iso()}",
        f"top_n={int(top_n)}",
        f"total_elite_source_edges={int(total_edges)}",
        f"total_elite_source_weight={total_weight}",
        f"elite_to_elite_edge_count={int(top40_edges)}",
        f"elite_to_elite_edge_weight={top40_weight}",
        f"elite_to_elite_edge_share={safe_divide(top40_edges, total_edges)}",
        f"elite_to_elite_weight_share={safe_divide(top40_weight, total_weight)}",
        f"degree_assortativity={degree_assortativity}",
        f"pagerank_assortativity={pagerank_assortativity}",
    ]
    (output_dir / "rich_club_summary.txt").write_text("\n".join(summary_lines) + "\n", encoding="utf-8")

    # Optional chart for quick visual.
    if not elite_summary.empty:
        plt.figure(figsize=(8, 5))
        plt.bar(elite_summary["target_group"], elite_summary["edge_weight_sum"])
        plt.ylabel("Interaction Weight from Top Sources")
        plt.xlabel("Target Group")
        plt.title(f"Rich-Club: Top-{int(top_n)} Source Interaction Allocation")
        plt.tight_layout()
        plt.savefig(output_dir / "rich_club_target_group_weight.png", dpi=150)
        plt.close()

    return {
        "top_n": int(top_n),
        "degree_assortativity": degree_assortativity,
        "pagerank_assortativity": pagerank_assortativity,
        "elite_to_elite_weight_share": safe_divide(top40_weight, total_weight),
    }


def jaccard_similarity(left_set: set[int], right_set: set[int]) -> tuple[int, int, float]:
    intersection_size = len(left_set.intersection(right_set))
    union_size = len(left_set.union(right_set))
    score = safe_divide(float(intersection_size), float(union_size)) if union_size > 0 else float("nan")
    return intersection_size, union_size, score


def run_cross_domain_analysis(
    *,
    domain_edges_raw_df,
    users_df,
    output_dir: Path,
    top_n: int,
) -> dict[str, Any]:
    import matplotlib.pyplot as plt
    import numpy as np
    import pandas as pd

    if domain_edges_raw_df.empty:
        raise RuntimeError("No domain-join interaction rows found for cross-domain analysis.")

    domain_df = domain_edges_raw_df.copy()
    domain_df["domain"] = domain_df.apply(
        lambda row: domain_from_category_type(row.get("category"), row.get("type")),
        axis=1,
    )
    domain_df = domain_df[domain_df["domain"].notna()].copy()
    if domain_df.empty:
        raise RuntimeError("No Core/ERC/Meta rows available after domain mapping.")

    domain_edges = (
        domain_df.groupby(["domain", "source_user_pk", "target_user_pk"], as_index=False)
        .agg(edge_weight=("edge_weight", "sum"), edge_events=("edge_weight", "count"))
        .sort_values(["domain", "edge_weight"], ascending=[True, False])
    )

    top_rows: list[dict[str, Any]] = []
    domain_sets: dict[str, set[int]] = {}

    for domain in ["Core", "ERC", "Meta"]:
        sub = domain_edges[domain_edges["domain"] == domain].copy()
        if sub.empty:
            domain_sets[domain] = set()
            continue
        graph = build_graph_from_edges(sub)
        ranked = pagerank_table_from_graph(graph, users_df)
        ranked["domain"] = domain
        top = ranked.head(int(top_n)).copy()
        top_rows.extend(top.to_dict(orient="records"))
        domain_sets[domain] = set(top["user_pk"].astype(int).tolist())

    top_actors_df = pd.DataFrame(top_rows)
    top_actors_df.to_csv(output_dir / "domain_top_actors.csv", index=False)

    pairs = [("Core", "ERC"), ("Core", "Meta"), ("ERC", "Meta")]
    sim_rows: list[dict[str, Any]] = []
    for left, right in pairs:
        inter, union, score = jaccard_similarity(domain_sets.get(left, set()), domain_sets.get(right, set()))
        sim_rows.append(
            {
                "domain_left": left,
                "domain_right": right,
                "top_n": int(top_n),
                "intersection_size": int(inter),
                "union_size": int(union),
                "jaccard_similarity": float(score),
            }
        )
    sim_df = pd.DataFrame(sim_rows)
    sim_df.to_csv(output_dir / "domain_jaccard_similarity.csv", index=False)

    summary_lines = [
        "Cross-Domain Oligarchy Summary",
        f"generated_at={utc_now_iso()}",
        f"top_n_per_domain={int(top_n)}",
        f"core_top_count={len(domain_sets.get('Core', set()))}",
        f"erc_top_count={len(domain_sets.get('ERC', set()))}",
        f"meta_top_count={len(domain_sets.get('Meta', set()))}",
    ]
    for row in sim_df.itertuples(index=False):
        summary_lines.append(
            "jaccard_{l}_vs_{r}={v}".format(
                l=row.domain_left.lower(),
                r=row.domain_right.lower(),
                v=row.jaccard_similarity,
            )
        )
    (output_dir / "domain_comparison_summary.txt").write_text("\n".join(summary_lines) + "\n", encoding="utf-8")

    # Optional heatmap.
    heat_domains = ["Core", "ERC", "Meta"]
    heat = np.ones((3, 3), dtype=float)
    for row in sim_df.itertuples(index=False):
        i = heat_domains.index(row.domain_left)
        j = heat_domains.index(row.domain_right)
        heat[i, j] = float(row.jaccard_similarity)
        heat[j, i] = float(row.jaccard_similarity)
    plt.figure(figsize=(5.5, 5))
    image = plt.imshow(heat, vmin=0, vmax=1, cmap="Blues")
    plt.colorbar(image, label="Jaccard Similarity")
    plt.xticks(range(3), heat_domains)
    plt.yticks(range(3), heat_domains)
    plt.title("Top-Actor Overlap Across Domains")
    plt.tight_layout()
    plt.savefig(output_dir / "domain_jaccard_heatmap.png", dpi=150)
    plt.close()

    return {
        "top_n": int(top_n),
        "domains_with_data": int(sum(1 for d in heat_domains if len(domain_sets.get(d, set())) > 0)),
    }


def run_authorship_discussion_analysis(
    *,
    authors_df,
    global_pagerank_df,
    users_df,
    output_dir: Path,
    top_n: int,
) -> dict[str, Any]:
    import matplotlib.pyplot as plt
    import pandas as pd

    if authors_df.empty:
        raise RuntimeError("No proposal author rows found for authorship-discussion analysis.")
    if global_pagerank_df.empty:
        raise RuntimeError("No discussion PageRank rows found for authorship-discussion analysis.")

    top_authors = (
        authors_df.sort_values(
            ["proposals_authored_count", "author_rows", "author_pid"],
            ascending=[False, False, True],
        )
        .head(int(top_n))
        .copy()
    )
    top_discussion = global_pagerank_df.head(int(top_n)).copy()

    available_user_pid_set = set(
        users_df["username_pid"].dropna().astype(str).str.strip().tolist()
    )
    top_authors["mapped_user_count"] = top_authors["author_pid"].map(
        lambda pid: 1 if str(pid) in available_user_pid_set else 0
    )

    discussion_pid_set = set(top_discussion["username_pid"].dropna().astype(str).str.strip().tolist())
    author_pid_set = set(top_authors["author_pid"].dropna().astype(str).str.strip().tolist())

    top_authors["is_in_top_discussion_actors"] = top_authors["author_pid"].isin(discussion_pid_set)
    top_discussion["is_also_top_author_pid"] = (
        top_discussion["username_pid"].fillna("").astype(str).isin(author_pid_set)
    )

    top_authors_public = top_authors[
        [
            "author_pid",
            "proposals_authored_count",
            "author_rows",
            "mapped_user_count",
            "is_in_top_discussion_actors",
        ]
    ].copy()
    top_authors_public["author_pid"] = top_authors_public["author_pid"].fillna("unmapped_author")
    top_authors_public.to_csv(output_dir / "top_authors.csv", index=False)
    top_discussion.to_csv(output_dir / "top_discussion_actors.csv", index=False)

    intersection = author_pid_set.intersection(discussion_pid_set)
    union = author_pid_set.union(discussion_pid_set)
    overlap_rows = [
        {"metric": "top_n", "value": int(top_n)},
        {"metric": "top_authors_count", "value": int(len(author_pid_set))},
        {"metric": "top_discussion_count", "value": int(len(discussion_pid_set))},
        {"metric": "intersection_size", "value": int(len(intersection))},
        {"metric": "overlap_pct_of_authors", "value": safe_divide(float(len(intersection)), float(len(author_pid_set)))},
        {"metric": "overlap_pct_of_discussion", "value": safe_divide(float(len(intersection)), float(len(discussion_pid_set)))},
        {"metric": "jaccard_similarity", "value": safe_divide(float(len(intersection)), float(len(union)))},
    ]
    overlap_df = pd.DataFrame(overlap_rows)
    overlap_df.to_csv(output_dir / "authorship_discussion_overlap.csv", index=False)

    summary_lines = [
        "Authorship vs Discussion Dominance Summary",
        f"generated_at={utc_now_iso()}",
        f"top_n={int(top_n)}",
        f"intersection_size={len(intersection)}",
        f"overlap_pct_of_authors={safe_divide(float(len(intersection)), float(len(author_pid_set)))}",
        f"overlap_pct_of_discussion={safe_divide(float(len(intersection)), float(len(discussion_pid_set)))}",
        f"jaccard_similarity={safe_divide(float(len(intersection)), float(len(union)))}",
        "intersection_pids=" + ",".join(sorted(intersection)),
    ]
    (output_dir / "separation_of_powers_summary.txt").write_text("\n".join(summary_lines) + "\n", encoding="utf-8")

    # Optional quick chart.
    plt.figure(figsize=(6, 4.5))
    plt.bar(["Top Authors", "Top Discussion", "Overlap"], [len(author_pid_set), len(discussion_pid_set), len(intersection)])
    plt.ylabel("Count")
    plt.title("Authorship vs Discussion Elite Overlap")
    plt.tight_layout()
    plt.savefig(output_dir / "authorship_discussion_overlap_counts.png", dpi=150)
    plt.close()

    return {
        "top_n": int(top_n),
        "intersection_size": int(len(intersection)),
    }


def main() -> None:
    args = parse_args()
    platforms = parse_csv_list(args.platforms)
    if not platforms:
        raise ValueError("No platforms provided. Use --platforms with at least one value.")

    try:
        import matplotlib.pyplot as plt  # noqa: F401
        import networkx as nx  # noqa: F401
        import numpy as np  # noqa: F401
        import pandas as pd  # noqa: F401
    except ImportError as exc:
        raise RuntimeError(
            "Missing dependencies. Install requirements before running analyze_rq2_network_structure.py."
        ) from exc

    db_path = resolve_db_path(args.db_path)
    output_dir = Path(args.output_dir)
    if not output_dir.is_absolute():
        output_dir = (PROJECT_ROOT / output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    db_connection = connect_ro(db_path)
    try:
        users_df = fetch_users(db_connection, platforms=platforms)
        global_edges_df = fetch_global_edges(db_connection, platforms=platforms)
        domain_edges_raw_df = fetch_domain_edges(db_connection, platforms=platforms)
        authors_df = fetch_authors(db_connection)
    finally:
        db_connection.close()

    users_df = add_actor_labels(users_df)
    global_graph = build_graph_from_edges(global_edges_df)
    global_pagerank_df = pagerank_table_from_graph(global_graph, users_df)

    rich_club_summary = run_rich_club_analysis(
        edges_df=global_edges_df,
        users_df=users_df,
        output_dir=output_dir,
        top_n=int(args.rich_club_top_n),
    )
    domain_summary = run_cross_domain_analysis(
        domain_edges_raw_df=domain_edges_raw_df,
        users_df=users_df,
        output_dir=output_dir,
        top_n=int(args.domain_top_n),
    )
    overlap_summary = run_authorship_discussion_analysis(
        authors_df=authors_df,
        global_pagerank_df=global_pagerank_df,
        users_df=users_df,
        output_dir=output_dir,
        top_n=int(args.overlap_top_n),
    )

    run_summary = {
        "generated_at": utc_now_iso(),
        "db_path": str(db_path),
        "output_dir": str(output_dir),
        "platforms": platforms,
        "graph_nodes": int(global_graph.number_of_nodes()),
        "graph_edges": int(global_graph.number_of_edges()),
        "rich_club": rich_club_summary,
        "cross_domain": domain_summary,
        "authorship_discussion": overlap_summary,
    }
    (output_dir / "rq2_network_structure_run_summary.json").write_text(
        json.dumps(run_summary, indent=2),
        encoding="utf-8",
    )

    print(
        "[analyze_rq2_network_structure] Complete. nodes={n} edges={e} output_dir={o}".format(
            n=global_graph.number_of_nodes(),
            e=global_graph.number_of_edges(),
            o=output_dir,
        )
    )


if __name__ == "__main__":
    main()
