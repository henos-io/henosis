"""`henosis sync` — materialise `graph_nodes`/`graph_edges` from the
compiled relationship bindings.

Refresh semantics: **full refresh per (entity_type, relationship)** in one
transaction — delete-and-reinsert that binding's edges — because full
refresh is the only mode that handles source deletes correctly. A failing
binding rolls back and is left with its previous edges in place (visible
staleness over silent deletion); other bindings continue.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from henosis.connectors.attach_base import ScanPushdown
from henosis.engine import planner
from henosis.graph import store as gstore
from henosis.ontology import store as ostore

if TYPE_CHECKING:  # avoid a runtime import cycle (engine imports graph indirectly)
    from henosis.engine.engine import HenosisEngine


# Sync skips a source table bigger than this rather than pre-materialising it
# into the local graph; those relationships resolve live per-id instead. Tunable
# per run with `henosis sync --max-rows`.
DEFAULT_MAX_SYNC_ROWS = 25_000_000


@dataclass
class SyncReport:
    nodes: int = 0
    edges: int = 0
    synced: list[tuple[str, str]] = field(default_factory=list)  # (entity_type, relationship)
    failed: list[tuple[str, str, str]] = field(default_factory=list)  # (..., error)
    # (entity_type, relationship | "*", source_table, row_count) skipped over the cap
    skipped: list[tuple[str, str, str, int]] = field(default_factory=list)


def _count_source_table(engine: HenosisEngine, attached: Any, table: str, conn: str) -> int:
    """Pushed `count(*)` of a source table — the optional pre-flight size gate."""
    sql = planner.build_table_count_query(attached, table)
    row = engine._execute(sql, [], conn).fetchone()
    return int(row[0]) if row and row[0] is not None else 0


def _count_rows(con: Any, sql: str, params: list[Any]) -> int:
    row = con.execute(sql, params).fetchone()
    return int(row[0]) if row and row[0] is not None else 0


def _edge_columns(binding: Any, rel_binding: dict[str, Any]) -> tuple[str, str, str, str]:
    """(from_prefix, to_prefix, from_col_sql, to_col_sql) for an FK or join-table
    relationship binding — the pieces the streamed INSERT...SELECT constructs its
    prefixed edge ids from. An absent to-side prefix ⇒ polymorphic: the column
    already holds a fully-qualified id."""
    q = planner._quote_ident
    if "column" in rel_binding:  # simple FK on the entity's own row
        return (
            binding.id_prefix,
            rel_binding.get("id_prefix") or "",
            q(binding.id_column),
            q(rel_binding["column"]),
        )
    return (  # join-table (many-to-many)
        rel_binding.get("via_from_prefix", binding.id_prefix),
        rel_binding.get("via_to_prefix") or "",
        q(rel_binding["via_from_column"]),
        q(rel_binding["via_to_column"]),
    )


def sync_graph(
    engine: HenosisEngine,
    max_rows: int | None = None,
    progress: Callable[[str], None] | None = None,
) -> SyncReport:
    """Rebuild the graph edge index from every EntityType's bound relationships.
    Reads the attached sources, writes graph_nodes/graph_edges on the ontology
    connection.

    STREAMING: each node/edge scan is fetched from the source in Arrow batches and
    inserted per batch with an `INSERT ... SELECT DISTINCT` that builds the
    prefixed ids and de-dups IN SQL — so nothing is materialised in Python and
    memory stays bounded to one batch regardless of table size. A billion-row
    fact-table relationship therefore never hangs; it just takes proportionally
    longer (per-relationship `progress` makes that visible).

    `max_rows` is an OPTIONAL cap: when set, a source table larger than it is
    SKIPPED (recorded in `report.skipped`) instead of streamed — for callers who
    prefer to bound sync's runtime and query those relationships live. Default
    (None) streams everything.
    """
    con = engine._session.con
    ostore.ensure_sync_and_graph_tables(con)
    # A graph rebuild is order-indifferent (edges are a set), so drop DuckDB's
    # insertion-order preservation — cheaper and lighter for the streamed INSERTs.
    con.execute("SET preserve_insertion_order=false")
    report = SyncReport()

    def _emit(msg: str) -> None:
        if progress is not None:
            progress(msg)

    for et in ostore.list_entity_types(con):
        binding = ostore.resolve_entity_type(con, et.name)
        if binding is None:
            continue  # schema-only type (no data_source) — nothing to sync
        attached = engine._resolve_attached(binding)

        # Optional pre-flight cap: the entity's own table backs both its nodes and
        # its FK edges, so an over-cap entity table skips the whole type.
        if max_rows is not None:
            entity_rows = _count_source_table(
                engine, attached, binding.source_table, binding.connection_name
            )
            if entity_rows > max_rows:
                report.skipped.append((et.name, "*", binding.source_table, entity_rows))
                continue

        # Nodes: stream the id column into a scratch stage, then one atomic
        # delete + dedup-flush (full refresh for this type).
        id_col_sql = planner._quote_ident(binding.id_column)
        _emit(f"nodes  {et.name} …")
        stage = "_sync_stage_nodes"
        con.execute(f"CREATE OR REPLACE TEMP TABLE {stage} (entity_id VARCHAR)")
        try:
            # Stream the source into the scratch stage OUTSIDE the write txn (the
            # slow part, and the connection registers per-batch views here); then
            # the delete + dedup-flush is one short atomic transaction.
            node_scan = ScanPushdown(select=id_col_sql)
            for src in attached.stream_scan(con, binding.source_table, node_scan):
                gstore.stage_nodes(con, stage, src, binding.id_prefix, id_col_sql)
            con.execute("BEGIN TRANSACTION")
            try:
                gstore.delete_nodes_for_type(con, et.name)
                gstore.flush_staged_nodes(con, stage, et.name)
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise
        finally:
            con.execute(f"DROP TABLE IF EXISTS {stage}")
        report.nodes += _count_rows(
            con, "SELECT count(*) FROM graph_nodes WHERE entity_type = ?", [et.name]
        )

        # Edges: stream per relationship binding, full refresh each.
        for rel_name, rel_binding in (binding.relationship_mapping or {}).items():
            scan_table = rel_binding.get("via_table", binding.source_table)
            # A join-table can be far bigger than the entity table (e.g. LINEITEM);
            # size-check it under the optional cap.
            if max_rows is not None and "via_table" in rel_binding:
                via_rows = _count_source_table(
                    engine, attached, scan_table, binding.connection_name
                )
                if via_rows > max_rows:
                    report.skipped.append((et.name, rel_name, scan_table, via_rows))
                    continue
            try:
                from_prefix, to_prefix, from_col, to_col = _edge_columns(binding, rel_binding)
                pushdown = ScanPushdown(
                    select=f"{from_col}, {to_col}",
                    where=f"{from_col} IS NOT NULL AND {to_col} IS NOT NULL",
                )
                _emit(f"edges  {et.name}.{rel_name} …")
                stage = "_sync_stage_edges"
                con.execute(
                    f"CREATE OR REPLACE TEMP TABLE {stage} (from_id VARCHAR, to_id VARCHAR)"
                )
                try:
                    # Stream into the scratch stage outside the write txn; delete +
                    # dedup-flush is then one short atomic transaction. A mid-stream
                    # failure leaves the prior edges intact (delete hasn't run yet).
                    for src in attached.stream_scan(con, scan_table, pushdown):
                        gstore.stage_edges(
                            con, stage, src, from_prefix, to_prefix, from_col, to_col
                        )
                    con.execute("BEGIN TRANSACTION")
                    try:
                        gstore.delete_edges_for_relationship(con, rel_name, from_prefix)
                        gstore.flush_staged_edges(con, stage, rel_name, binding.connection_name)
                        ostore.update_sync_watermark(con, et.name, section=rel_name)
                        con.execute("COMMIT")
                    except Exception:
                        con.execute("ROLLBACK")
                        raise
                finally:
                    con.execute(f"DROP TABLE IF EXISTS {stage}")
                report.edges += _count_rows(
                    con,
                    "SELECT count(*) FROM graph_edges WHERE relationship = ? "
                    "AND starts_with(from_id, ?)",
                    [rel_name, from_prefix],
                )
                report.synced.append((et.name, rel_name))
            except Exception as exc:  # leave prior edges; record and continue
                report.failed.append((et.name, rel_name, str(exc)))

    return report
