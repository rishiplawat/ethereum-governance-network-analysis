from __future__ import annotations

import argparse
from pathlib import Path

from project_utils import PROJECT_ROOT, connect_ro, resolve_db_path


def table_columns(db_connection, table_name: str) -> set[str]:
    cursor = db_connection.cursor()
    cursor.execute(f"PRAGMA table_info({table_name})")
    return {row[1] for row in cursor.fetchall()}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build governance interaction graph and report centrality metrics."
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="Path to SQLite database (default: project root eip_network.db or EIP_DB_PATH env var).",
    )
    parser.add_argument(
        "--interaction-types",
        default="reply,mention",
        help="Comma-separated interaction types to include.",
    )
    parser.add_argument(
        "--output-plot",
        default="degree_distribution.png",
        help="Output path for degree distribution plot.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()

    try:
        import matplotlib.pyplot as plt
        import networkx as nx
        import pandas as pd
    except ImportError as exc:
        raise RuntimeError(
            "Missing analysis dependencies. Install requirements before running build_graph.py."
        ) from exc

    db_path = resolve_db_path(args.db_path)
    interaction_types = [
        item.strip().lower() for item in args.interaction_types.split(",") if item.strip()
    ]
    output_plot = Path(args.output_plot)
    if not output_plot.is_absolute():
        output_plot = (PROJECT_ROOT / output_plot).resolve()

    db = connect_ro(db_path)
    interaction_columns = table_columns(db, "interactions")
    user_columns = table_columns(db, "users") if "users" in {
        row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
    } else set()
    use_canonical_query = {
        "source_user_pk",
        "target_user_pk",
        "interaction_type",
    }.issubset(interaction_columns) and {"user_pk", "username_pid"}.issubset(user_columns)

    if use_canonical_query:
        if interaction_types:
            placeholders = ",".join("?" for _ in interaction_types)
            query = f"""
                SELECT
                    COALESCE(su.username_pid, 'uid_' || CAST(su.user_pk AS TEXT)) AS source_username,
                    COALESCE(tu.username_pid, 'uid_' || CAST(tu.user_pk AS TEXT)) AS target_username,
                    COALESCE(SUM(i.weight), 1) AS weight
                FROM interactions i
                JOIN users su ON su.user_pk = i.source_user_pk
                JOIN users tu ON tu.user_pk = i.target_user_pk
                WHERE i.interaction_type IN ({placeholders})
                GROUP BY source_username, target_username
            """
            edges_df = pd.read_sql_query(query, db, params=interaction_types)
        else:
            query = """
                SELECT
                    COALESCE(su.username_pid, 'uid_' || CAST(su.user_pk AS TEXT)) AS source_username,
                    COALESCE(tu.username_pid, 'uid_' || CAST(tu.user_pk AS TEXT)) AS target_username,
                    COALESCE(SUM(i.weight), 1) AS weight
                FROM interactions i
                JOIN users su ON su.user_pk = i.source_user_pk
                JOIN users tu ON tu.user_pk = i.target_user_pk
                GROUP BY source_username, target_username
            """
            edges_df = pd.read_sql_query(query, db)
    else:
        if interaction_types and "interaction_type" in interaction_columns:
            placeholders = ",".join("?" for _ in interaction_types)
            query = f"""
                SELECT
                    source_username,
                    target_username,
                    COALESCE(SUM(weight), 1) as weight
                FROM interactions
                WHERE interaction_type IN ({placeholders})
                GROUP BY source_username, target_username
            """
            edges_df = pd.read_sql_query(query, db, params=interaction_types)
        else:
            query = """
                SELECT
                    source_username,
                    target_username,
                    COALESCE(SUM(weight), 1) as weight
                FROM interactions
                GROUP BY source_username, target_username
            """
            edges_df = pd.read_sql_query(query, db)
    db.close()

    if edges_df.empty:
        print("[build_graph] No interactions found for selected interaction types.")
        return

    graph = nx.from_pandas_edgelist(
        edges_df,
        source="source_username",
        target="target_username",
        edge_attr="weight",
        create_using=nx.DiGraph(),
    )

    print(
        f"[build_graph] Graph built with {graph.number_of_nodes()} nodes and {graph.number_of_edges()} edges."
    )

    try:
        pagerank = nx.pagerank(graph, weight="weight")
    except Exception:
        from networkx.algorithms.link_analysis.pagerank_alg import _pagerank_python

        pagerank = _pagerank_python(graph, weight="weight")
    pagerank_sorted = sorted(pagerank.items(), key=lambda item: item[1], reverse=True)

    print("\nTop 10 Actors by PageRank (Influence):")
    for rank, (user, score) in enumerate(pagerank_sorted[:10], 1):
        print(f"{rank}. {user} (Score: {score:.4f})")

    degrees = [graph.degree(node) for node in graph.nodes()]
    degree_counts = pd.Series(degrees).value_counts().sort_index()

    plt.figure(figsize=(10, 6))
    plt.scatter(degree_counts.index, degree_counts.values, color="blue", alpha=0.7)
    plt.xscale("log")
    plt.yscale("log")
    plt.title("Log-Log Degree Distribution of Governance Interaction Graph")
    plt.xlabel("Degree (Number of Connections)")
    plt.ylabel("Frequency")
    plt.grid(True, which="both", ls="--", alpha=0.2)

    output_plot.parent.mkdir(parents=True, exist_ok=True)
    plt.savefig(output_plot)
    print(f"\n[build_graph] Plot saved: {output_plot}")


if __name__ == "__main__":
    main()
