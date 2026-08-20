"""Graph store writes (`graph_nodes`/`graph_edges`) + a report helper.

Populated only by `henosis sync` (see `sync.py`); `henosis compile` never
touches these tables. Edges are id→id topology (routing), not
entity/observation payloads — those hydrate live at query time.
"""

from __future__ import annotations

import duckdb


def delete_nodes_for_type(con: duckdb.DuckDBPyConnection, entity_type: str) -> None:
    con.execute("DELETE FROM graph_nodes WHERE entity_type = ?", [entity_type])


# Streaming sync stages each scan batch into a constraint-free TEMP table (bulk
# appends, prefix built in SQL, no per-batch dedup) and flushes once at the end
# with a single DISTINCT + ON CONFLICT insert into the real table. Memory stays
# bounded to one batch — the stage spills to disk.


def stage_nodes(
    con: duckdb.DuckDBPyConnection, stage: str, src: str, id_prefix: str, id_col_sql: str
) -> None:
    """Append one scan batch of prefixed node ids to the staging table `stage`."""
    con.execute(
        f"INSERT INTO {stage} SELECT ? || CAST({id_col_sql} AS VARCHAR) "
        f"FROM {src} WHERE {id_col_sql} IS NOT NULL",
        [id_prefix],
    )


def flush_staged_nodes(con: duckdb.DuckDBPyConnection, stage: str, entity_type: str) -> None:
    """One dedup insert of the staged ids into graph_nodes."""
    con.execute(
        f"INSERT INTO graph_nodes (entity_id, entity_type) "
        f"SELECT DISTINCT entity_id, ? FROM {stage} ON CONFLICT (entity_id) DO NOTHING",
        [entity_type],
    )


def stage_edges(
    con: duckdb.DuckDBPyConnection,
    stage: str,
    src: str,
    from_prefix: str,
    to_prefix: str,
    from_col_sql: str,
    to_col_sql: str,
) -> None:
    """Append one scan batch of prefixed (from_id, to_id) pairs to `stage`."""
    con.execute(
        f"INSERT INTO {stage} SELECT ? || CAST({from_col_sql} AS VARCHAR), "
        f"? || CAST({to_col_sql} AS VARCHAR) FROM {src} "
        f"WHERE {from_col_sql} IS NOT NULL AND {to_col_sql} IS NOT NULL",
        [from_prefix, to_prefix],
    )


def flush_staged_edges(
    con: duckdb.DuckDBPyConnection, stage: str, relationship: str, source_id: str
) -> None:
    """One dedup insert of the staged pairs into graph_edges."""
    con.execute(
        f"INSERT INTO graph_edges "
        f"(from_id, relationship, to_id, valid_from, valid_to, source_id) "
        f"SELECT DISTINCT from_id, ?, to_id, NULL, NULL, ? FROM {stage} "
        f"ON CONFLICT (from_id, relationship, to_id) DO NOTHING",
        [relationship, source_id],
    )


def delete_edges_for_relationship(
    con: duckdb.DuckDBPyConnection, relationship: str, from_prefix: str
) -> None:
    """Full-refresh scope: every edge of `relationship` originating from an
    entity of the type owning `from_prefix` (from_id is id-prefixed)."""
    con.execute(
        "DELETE FROM graph_edges WHERE relationship = ? AND starts_with(from_id, ?)",
        [relationship, from_prefix],
    )


def graph_report(con: duckdb.DuckDBPyConnection) -> dict[str, object]:
    """Node/edge counts + per-relationship edge counts, for `henosis graph`."""
    nodes_row = con.execute("SELECT count(*) FROM graph_nodes").fetchone()
    edges_row = con.execute("SELECT count(*) FROM graph_edges").fetchone()
    node_count = nodes_row[0] if nodes_row else 0
    edge_count = edges_row[0] if edges_row else 0
    per_rel = con.execute(
        "SELECT relationship, count(*) FROM graph_edges GROUP BY relationship ORDER BY relationship"
    ).fetchall()
    return {
        "nodes": node_count,
        "edges": edge_count,
        "edges_by_relationship": {r[0]: r[1] for r in per_rel},
    }
