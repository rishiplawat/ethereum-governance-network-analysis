from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any, Iterable, Optional

from project_utils import (
    PROJECT_ROOT,
    actor_label_from_pid,
    connect_ro,
    resolve_db_path,
    utc_now_iso,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build read-only analysis extracts and RQ1 baseline outputs from canonical DB."
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="Path to SQLite database (default: project root eip_network.db or EIP_DB_PATH env var).",
    )
    parser.add_argument(
        "--output-dir",
        default="analysis_outputs/rq1_baseline",
        help="Output directory for analysis datasets/plots.",
    )
    parser.add_argument(
        "--platforms",
        default="magicians,github",
        help="Comma-separated platforms to include.",
    )
    parser.add_argument(
        "--interaction-types",
        default="reply,mention,quote",
        help="Comma-separated interaction types to include.",
    )
    parser.add_argument(
        "--betweenness-k",
        type=int,
        default=200,
        help="Sample size for approximate betweenness centrality on larger graphs.",
    )
    parser.add_argument(
        "--compute-girvan",
        action="store_true",
        help="Compute level-1 Girvan-Newman split for small graphs.",
    )
    parser.add_argument(
        "--girvan-max-edges",
        type=int,
        default=5000,
        help="Max undirected edge count for Girvan-Newman calculation.",
    )
    return parser.parse_args()


def parse_csv_list(raw_value: str) -> list[str]:
    return [item.strip().lower() for item in raw_value.split(",") if item.strip()]


def sql_in_clause(values: list[str]) -> tuple[str, list[str]]:
    placeholders = ",".join("?" for _ in values)
    return f"({placeholders})", values


def gini(values: Iterable[float]) -> float:
    data = [float(v) for v in values if v is not None and float(v) >= 0]
    if not data:
        return 0.0
    if sum(data) == 0:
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


def nakamoto_coefficient(values: Iterable[float], threshold: float = 0.51) -> int:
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


def lorenz_points(values: Iterable[float]) -> tuple[list[float], list[float]]:
    data = [float(v) for v in values if v is not None and float(v) >= 0]
    if not data:
        return [0.0, 1.0], [0.0, 1.0]
    sorted_vals = sorted(data)
    total = sum(sorted_vals)
    if total <= 0:
        n = len(sorted_vals)
        x_vals = [index / n for index in range(n + 1)]
        y_vals = [0.0 for _ in range(n + 1)]
        return x_vals, y_vals

    cumulative = 0.0
    y_vals = [0.0]
    for value in sorted_vals:
        cumulative += value
        y_vals.append(cumulative / total)

    n = len(sorted_vals)
    x_vals = [index / n for index in range(n + 1)]
    return x_vals, y_vals


def fetch_dataframes(
    db_connection,
    *,
    platforms: list[str],
    interaction_types: list[str],
):
    import pandas as pd

    platform_clause, platform_params = sql_in_clause(platforms)
    interaction_clause, interaction_params = sql_in_clause(interaction_types)

    edge_query = f"""
        SELECT
            i.platform,
            i.interaction_type,
            i.source_user_pk,
            i.target_user_pk,
            SUM(COALESCE(i.weight, 1)) AS edge_weight,
            COUNT(*) AS event_count
        FROM interactions i
        WHERE i.platform IN {platform_clause}
            AND i.interaction_type IN {interaction_clause}
            AND i.source_user_pk IS NOT NULL
            AND i.target_user_pk IS NOT NULL
        GROUP BY
            i.platform,
            i.interaction_type,
            i.source_user_pk,
            i.target_user_pk
    """
    edges = pd.read_sql_query(
        edge_query,
        db_connection,
        params=platform_params + interaction_params,
    )

    users_query = f"""
        SELECT
            u.user_pk,
            u.platform,
            u.username_pid
        FROM users u
        WHERE u.platform IN {platform_clause}
    """
    users = pd.read_sql_query(users_query, db_connection, params=platform_params)

    posts_query = f"""
        SELECT
            p.user_pk,
            COUNT(*) AS posts_count,
            COUNT(DISTINCT p.thread_pk) AS threads_participated,
            MIN(p.created_at) AS first_post_at,
            MAX(p.created_at) AS last_post_at
        FROM posts p
        WHERE p.platform IN {platform_clause}
            AND p.user_pk IS NOT NULL
        GROUP BY p.user_pk
    """
    posts = pd.read_sql_query(posts_query, db_connection, params=platform_params)

    return edges, users, posts


def ensure_output_dir(base: Path, scope_name: str) -> Path:
    scope_dir = base / scope_name
    scope_dir.mkdir(parents=True, exist_ok=True)
    return scope_dir


def label_for_user_row(row) -> str:
    return actor_label_from_pid(
        username_pid=row.get("username_pid"),
        user_pk=row.get("user_pk"),
    )


def compute_scope_outputs(
    *,
    scope_name: str,
    edges_df,
    users_df,
    posts_df,
    output_root: Path,
    betweenness_k: int,
    compute_girvan: bool,
    girvan_max_edges: int,
) -> dict[str, Any]:
    import matplotlib.pyplot as plt
    import networkx as nx
    import pandas as pd

    scope_dir = ensure_output_dir(output_root, scope_name)

    if edges_df.empty:
        summary = {
            "scope": scope_name,
            "generated_at": utc_now_iso(),
            "status": "no_edges",
        }
        (scope_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        return summary

    edge_events_path = scope_dir / "edge_events.csv"
    edges_df.to_csv(edge_events_path, index=False)

    edges_agg = (
        edges_df.groupby(["source_user_pk", "target_user_pk"], as_index=False)
        .agg(edge_weight=("edge_weight", "sum"), event_count=("event_count", "sum"))
        .sort_values(["edge_weight", "event_count"], ascending=False)
    )
    edges_agg_path = scope_dir / "edge_list_aggregated.csv"
    edges_agg.to_csv(edges_agg_path, index=False)

    by_type_dir = scope_dir / "edges_by_interaction_type"
    by_type_dir.mkdir(parents=True, exist_ok=True)
    for interaction_type in sorted(edges_df["interaction_type"].dropna().unique()):
        type_df = (
            edges_df[edges_df["interaction_type"] == interaction_type]
            .groupby(["source_user_pk", "target_user_pk"], as_index=False)
            .agg(edge_weight=("edge_weight", "sum"), event_count=("event_count", "sum"))
        )
        type_df.to_csv(by_type_dir / f"{interaction_type}.csv", index=False)

    graph = nx.DiGraph()
    for row in edges_agg.itertuples(index=False):
        graph.add_edge(
            int(row.source_user_pk),
            int(row.target_user_pk),
            weight=float(row.edge_weight),
            event_count=int(row.event_count),
        )

    for source_node, target_node, attrs in graph.edges(data=True):
        weight = float(attrs.get("weight", 1.0))
        attrs["distance"] = 1.0 / weight if weight > 0 else 1.0

    user_meta = users_df.copy()
    user_meta["actor_label"] = user_meta.apply(label_for_user_row, axis=1)
    user_meta = user_meta.drop_duplicates(subset=["user_pk"])

    actor_rows: list[dict[str, Any]] = []
    try:
        pagerank_scores = nx.pagerank(graph, weight="weight")
    except Exception:
        # NetworkX 3.6 defaults PageRank to SciPy backend; fallback keeps script runnable when SciPy is broken.
        from networkx.algorithms.link_analysis.pagerank_alg import _pagerank_python

        pagerank_scores = _pagerank_python(graph, weight="weight")
    node_count = graph.number_of_nodes()

    if node_count <= max(2, betweenness_k):
        betweenness_scores = nx.betweenness_centrality(
            graph,
            normalized=True,
            weight="distance",
        )
        betweenness_mode = "exact"
    else:
        sample_k = min(betweenness_k, node_count)
        betweenness_scores = nx.betweenness_centrality(
            graph,
            k=sample_k,
            normalized=True,
            weight="distance",
            seed=42,
        )
        betweenness_mode = f"approx_k_{sample_k}"

    undirected_graph = graph.to_undirected()
    try:
        eigenvector_scores = nx.eigenvector_centrality(undirected_graph, weight="weight", max_iter=1000)
    except Exception:
        eigenvector_scores = {node: 0.0 for node in undirected_graph.nodes()}

    try:
        core_numbers = nx.core_number(undirected_graph) if undirected_graph.number_of_edges() > 0 else {
            node: 0 for node in undirected_graph.nodes()
        }
    except Exception:
        core_numbers = {node: 0 for node in undirected_graph.nodes()}

    louvain_communities: list[set[int]] = []
    community_id_by_node: dict[int, int] = {}
    louvain_modularity: Optional[float] = None
    if undirected_graph.number_of_edges() > 0:
        louvain_communities = nx.community.louvain_communities(
            undirected_graph,
            weight="weight",
            seed=42,
        )
        for community_index, members in enumerate(louvain_communities, start=1):
            for node in members:
                community_id_by_node[int(node)] = community_index
        louvain_modularity = nx.community.modularity(
            undirected_graph,
            louvain_communities,
            weight="weight",
        )

    girvan_modularity: Optional[float] = None
    girvan_status = "not_requested"
    if compute_girvan:
        if undirected_graph.number_of_edges() <= girvan_max_edges and undirected_graph.number_of_edges() > 0:
            try:
                first_split = next(nx.community.girvan_newman(undirected_graph))
                girvan_modularity = nx.community.modularity(
                    undirected_graph,
                    first_split,
                    weight="weight",
                )
                girvan_status = "computed_level_1"
            except Exception as exc:
                girvan_status = f"failed:{exc}"
        else:
            girvan_status = f"skipped_large_graph_edges>{girvan_max_edges}"

    posts_by_user = posts_df.set_index("user_pk").to_dict(orient="index") if not posts_df.empty else {}
    user_meta_by_pk = user_meta.set_index("user_pk").to_dict(orient="index") if not user_meta.empty else {}

    for node in graph.nodes():
        node_int = int(node)
        user_meta_row = user_meta_by_pk.get(node_int, {})
        posts_row = posts_by_user.get(node_int, {})
        actor_rows.append(
            {
                "user_pk": node_int,
                "platform": user_meta_row.get("platform"),
                "username_pid": user_meta_row.get("username_pid"),
                "actor_label": user_meta_row.get("actor_label", actor_label_from_pid(username_pid=None, user_pk=node_int)),
                "posts_count": int(posts_row.get("posts_count", 0) or 0),
                "threads_participated": int(posts_row.get("threads_participated", 0) or 0),
                "first_post_at": posts_row.get("first_post_at"),
                "last_post_at": posts_row.get("last_post_at"),
                "in_degree": int(graph.in_degree(node)),
                "out_degree": int(graph.out_degree(node)),
                "total_degree": int(graph.degree(node)),
                "in_strength": float(graph.in_degree(node, weight="weight")),
                "out_strength": float(graph.out_degree(node, weight="weight")),
                "total_strength": float(graph.degree(node, weight="weight")),
                "pagerank": float(pagerank_scores.get(node, 0.0)),
                "betweenness": float(betweenness_scores.get(node, 0.0)),
                "eigenvector_undirected": float(eigenvector_scores.get(node, 0.0)),
                "core_number": int(core_numbers.get(node, 0)),
                "louvain_community_id": int(community_id_by_node.get(node_int, 0)),
            }
        )

    actor_df = pd.DataFrame(actor_rows)
    actor_df = actor_df.sort_values("pagerank", ascending=False)
    actor_df.to_csv(scope_dir / "actor_metrics.csv", index=False)

    top_metrics_rows: list[dict[str, Any]] = []
    metric_columns = [
        "pagerank",
        "betweenness",
        "eigenvector_undirected",
        "core_number",
        "total_strength",
        "posts_count",
    ]
    for metric_name in metric_columns:
        if metric_name not in actor_df.columns:
            continue
        top_slice = actor_df.sort_values([metric_name, "user_pk"], ascending=[False, True]).head(20)[
            ["user_pk", "actor_label", metric_name]
        ]
        for rank, item in enumerate(top_slice.itertuples(index=False), start=1):
            top_metrics_rows.append(
                {
                    "metric": metric_name,
                    "rank": rank,
                    "user_pk": int(item.user_pk),
                    "actor_label": item.actor_label,
                    "value": float(getattr(item, metric_name)),
                }
            )
    pd.DataFrame(top_metrics_rows).to_csv(scope_dir / "top_actors_by_metric.csv", index=False)

    participation_values = actor_df["posts_count"].astype(float).tolist()
    strength_values = actor_df["out_strength"].astype(float).tolist()
    entropy, entropy_norm = shannon_entropy(participation_values)
    strength_entropy, strength_entropy_norm = shannon_entropy(strength_values)

    inequality_rows = [
        {"metric": "gini_posts_count", "value": gini(participation_values)},
        {"metric": "gini_out_strength", "value": gini(strength_values)},
        {"metric": "entropy_posts_count", "value": entropy},
        {"metric": "entropy_posts_count_normalized", "value": entropy_norm},
        {"metric": "entropy_out_strength", "value": strength_entropy},
        {"metric": "entropy_out_strength_normalized", "value": strength_entropy_norm},
        {"metric": "nakamoto_posts_count_51pct", "value": float(nakamoto_coefficient(participation_values, 0.51))},
        {"metric": "nakamoto_out_strength_51pct", "value": float(nakamoto_coefficient(strength_values, 0.51))},
    ]
    inequality_df = pd.DataFrame(inequality_rows)
    inequality_df.to_csv(scope_dir / "inequality_metrics.csv", index=False)

    community_rows: list[dict[str, Any]] = []
    for community_index, members in enumerate(louvain_communities, start=1):
        community_rows.append(
            {
                "community_id": community_index,
                "member_count": len(members),
            }
        )
    pd.DataFrame(community_rows).sort_values("member_count", ascending=False).to_csv(
        scope_dir / "louvain_communities.csv",
        index=False,
    )

    network_summary = {
        "scope": scope_name,
        "generated_at": utc_now_iso(),
        "nodes": graph.number_of_nodes(),
        "edges": graph.number_of_edges(),
        "density_directed": nx.density(graph),
        "average_clustering_undirected": nx.average_clustering(undirected_graph, weight="weight")
        if undirected_graph.number_of_nodes() > 1
        else 0.0,
        "connected_components_undirected": nx.number_connected_components(undirected_graph)
        if undirected_graph.number_of_nodes() > 0
        else 0,
        "louvain_community_count": len(louvain_communities),
        "louvain_modularity": louvain_modularity,
        "girvan_status": girvan_status,
        "girvan_level1_modularity": girvan_modularity,
        "betweenness_mode": betweenness_mode,
    }
    (scope_dir / "summary.json").write_text(json.dumps(network_summary, indent=2), encoding="utf-8")

    plt.figure(figsize=(9, 6))
    degree_counts = actor_df["total_degree"].value_counts().sort_index()
    plt.scatter(degree_counts.index, degree_counts.values, alpha=0.75)
    plt.xscale("log")
    plt.yscale("log")
    plt.xlabel("Total Degree")
    plt.ylabel("Frequency")
    plt.title(f"Degree Distribution (log-log) - {scope_name}")
    plt.grid(True, which="both", linestyle="--", alpha=0.2)
    plt.tight_layout()
    plt.savefig(scope_dir / "degree_distribution_loglog.png", dpi=150)
    plt.close()

    x_vals, y_vals = lorenz_points(participation_values)
    plt.figure(figsize=(8, 6))
    plt.plot(x_vals, y_vals, label="Lorenz curve")
    plt.plot([0, 1], [0, 1], linestyle="--", label="Equality line")
    plt.xlabel("Cumulative share of actors")
    plt.ylabel("Cumulative share of posts")
    plt.title(f"Lorenz Curve (Posts Participation) - {scope_name}")
    plt.legend()
    plt.grid(True, alpha=0.2)
    plt.tight_layout()
    plt.savefig(scope_dir / "lorenz_curve_posts.png", dpi=150)
    plt.close()

    top20 = actor_df.sort_values(["pagerank", "user_pk"], ascending=[False, True]).head(20).sort_values("pagerank")
    plt.figure(figsize=(11, 8))
    plt.barh(top20["actor_label"], top20["pagerank"])
    plt.xlabel("PageRank")
    plt.title(f"Top 20 Actors by PageRank - {scope_name}")
    plt.tight_layout()
    plt.savefig(scope_dir / "top20_pagerank.png", dpi=150)
    plt.close()

    interaction_counts = (
        edges_df.groupby("interaction_type", as_index=False)
        .agg(total_weight=("edge_weight", "sum"), event_count=("event_count", "sum"))
        .sort_values("total_weight", ascending=False)
    )
    interaction_counts.to_csv(scope_dir / "interaction_type_counts.csv", index=False)
    plt.figure(figsize=(8, 6))
    plt.bar(interaction_counts["interaction_type"], interaction_counts["total_weight"])
    plt.xlabel("Interaction Type")
    plt.ylabel("Total Edge Weight")
    plt.title(f"Interaction Type Volume - {scope_name}")
    plt.tight_layout()
    plt.savefig(scope_dir / "interaction_type_volume.png", dpi=150)
    plt.close()

    if community_rows:
        community_sizes_df = pd.DataFrame(community_rows).sort_values("member_count", ascending=False).head(20)
        plt.figure(figsize=(10, 6))
        plt.bar(community_sizes_df["community_id"].astype(str), community_sizes_df["member_count"])
        plt.xlabel("Louvain Community ID")
        plt.ylabel("Members")
        plt.title(f"Top Louvain Community Sizes - {scope_name}")
        plt.tight_layout()
        plt.savefig(scope_dir / "louvain_community_sizes.png", dpi=150)
        plt.close()

    return {
        "scope": scope_name,
        "status": "ok",
        "nodes": graph.number_of_nodes(),
        "edges": graph.number_of_edges(),
        "output_dir": str(scope_dir),
    }


def main() -> None:
    args = parse_args()

    try:
        import matplotlib  # noqa: F401
        import networkx  # noqa: F401
        import pandas  # noqa: F401
    except ImportError as exc:
        raise RuntimeError(
            "Missing analysis dependencies. Install requirements before running build_analysis_views.py."
        ) from exc

    db_path = resolve_db_path(args.db_path)
    output_dir = Path(args.output_dir)
    if not output_dir.is_absolute():
        output_dir = (PROJECT_ROOT / output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    platforms = parse_csv_list(args.platforms)
    interaction_types = parse_csv_list(args.interaction_types)
    if not platforms:
        raise ValueError("No platforms provided.")
    if not interaction_types:
        raise ValueError("No interaction types provided.")

    db_connection = connect_ro(db_path)
    try:
        edges_df, users_df, posts_df = fetch_dataframes(
            db_connection,
            platforms=platforms,
            interaction_types=interaction_types,
        )
    finally:
        db_connection.close()

    manifest: dict[str, Any] = {
        "generated_at": utc_now_iso(),
        "db_path": str(db_path),
        "platforms": platforms,
        "interaction_types": interaction_types,
        "scopes": [],
    }

    overall_edges = edges_df.copy()
    overall_users = users_df[users_df["platform"].isin(platforms)].copy()
    overall_posts = posts_df.copy()
    manifest["scopes"].append(
        compute_scope_outputs(
            scope_name="overall",
            edges_df=overall_edges,
            users_df=overall_users,
            posts_df=overall_posts,
            output_root=output_dir,
            betweenness_k=args.betweenness_k,
            compute_girvan=args.compute_girvan,
            girvan_max_edges=args.girvan_max_edges,
        )
    )

    for platform in platforms:
        platform_edges = edges_df[edges_df["platform"] == platform].copy()
        platform_users = users_df[users_df["platform"] == platform].copy()
        user_ids = set(platform_users["user_pk"].astype(int).tolist())
        platform_posts = posts_df[posts_df["user_pk"].isin(user_ids)].copy()
        manifest["scopes"].append(
            compute_scope_outputs(
                scope_name=f"platform_{platform}",
                edges_df=platform_edges,
                users_df=platform_users,
                posts_df=platform_posts,
                output_root=output_dir,
                betweenness_k=args.betweenness_k,
                compute_girvan=args.compute_girvan,
                girvan_max_edges=args.girvan_max_edges,
            )
        )

    manifest_path = output_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"[build_analysis_views] Complete. Manifest: {manifest_path}")
    for scope_info in manifest["scopes"]:
        print(
            "[build_analysis_views] scope={scope} status={status} nodes={nodes} edges={edges}".format(
                scope=scope_info.get("scope"),
                status=scope_info.get("status"),
                nodes=scope_info.get("nodes", 0),
                edges=scope_info.get("edges", 0),
            )
        )


if __name__ == "__main__":
    main()
