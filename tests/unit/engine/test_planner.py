from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb
import pytest

from henosis.connectors.attach_base import (
    AttachedConnection,
    CatalogAttachedConnection,
    ScanPushdown,
)
from henosis.connectors.duckdb_ext import render_snowflake_scan_sql
from henosis.engine import planner
from henosis.engine.types import (
    EntityFilters,
    EntityNotFound,
    FieldNotFound,
    FieldNotSupported,
    TemporalError,
)
from henosis.ontology import store
from henosis.ontology.store import PrimaryBinding


def _binding(**overrides: Any) -> PrimaryBinding:
    base: dict[str, Any] = dict(
        entity_type_name="Well",
        extends=None,
        abstract=False,
        source_table="wells",
        id_column="id",
        id_prefix="well:",
        column_mapping={
            "identity.name": "name",
            "state.status": {"expr": "upper(status)"},
        },
        relationship_mapping={},
        connection_name="db",
        connection_type="sqlite",
        config={},
        valid_from_column=None,
        valid_to_column=None,
    )
    base.update(overrides)
    return PrimaryBinding(**base)


ATTACHED = CatalogAttachedConnection(alias="db")


class _RecordingSnowflake(AttachedConnection):
    """A pushdown connection that records the (table, ScanPushdown) the planner
    hands it and returns a placeholder view name — mirroring the real native
    driver, which fetches the pushed native SQL and returns the LOCAL relation's
    name (so the pushed SQL is no longer visible in the planner's output). Tests
    assert the pushed native SQL by rendering the recorded pushdown."""

    pushes_down = True
    schema = "TPCH_SF1"

    def __init__(self) -> None:
        self.scans: list[tuple[str, ScanPushdown | None]] = []

    def scan(self, table: str, pushdown: ScanPushdown | None = None) -> str:
        self.scans.append((table, pushdown))
        return f"__sf_view_{len(self.scans)}__"

    def from_clause(self, table: str) -> str:
        return self.scan(table, None)

    def round_trip_check(self, con: duckdb.DuckDBPyConnection) -> None:
        pass

    def pushed_sql(self, index: int = 0) -> str:
        table, pushdown = self.scans[index]
        return render_snowflake_scan_sql(self.schema, table, pushdown)


@pytest.fixture
def con() -> duckdb.DuckDBPyConnection:
    connection = duckdb.connect(":memory:")
    store.rebuild_ontology_schema(connection)
    yield connection
    connection.close()


def _seed_well_type(con: duckdb.DuckDBPyConnection) -> None:
    store.insert_entity_type(con, store.EntityTypeRow("Well", "PhysicalAsset", False, None))
    store.insert_entity_type(con, store.EntityTypeRow("Field", "Location", False, None))
    store.insert_entity_property(
        con,
        store.EntityPropertyRow(
            entity_type_name="Well", section="identity", name="name", value_type="string"
        ),
    )
    store.insert_entity_property(
        con,
        store.EntityPropertyRow(
            entity_type_name="Well", section="state", name="status", value_type="string"
        ),
    )
    store.insert_entity_property(
        con,
        store.EntityPropertyRow(
            entity_type_name="Well",
            section="state",
            name="health_index",
            value_type="float",
            derived_from={"inputs": {}, "expr": "1"},
        ),
    )
    store.insert_entity_property(
        con,
        store.EntityPropertyRow(
            entity_type_name="Well", section="observations", name="water_cut", value_type="float"
        ),
    )
    store.insert_relationship_type(
        con, store.RelationshipTypeRow(entity_type_name="Well", name="field", target_type="Field")
    )
    con.execute(
        "INSERT INTO entity_documents (entity_type_name, name, media_type, cardinality) "
        "VALUES (?, ?, ?, ?)",
        ["Well", "completion_report", "application/pdf", "one"],
    )


# --- column_sql / strip_id_prefix -------------------------------------------


def test_column_sql_bare_column() -> None:
    assert planner.column_sql("name") == '"name"'


def test_column_sql_expr() -> None:
    assert planner.column_sql({"expr": "total_depth_ft * 0.3048"}) == "(total_depth_ft * 0.3048)"


def test_strip_id_prefix() -> None:
    assert planner.strip_id_prefix(_binding(), "well:123") == "123"


def test_strip_id_prefix_mismatch_raises_entity_not_found() -> None:
    with pytest.raises(EntityNotFound):
        planner.strip_id_prefix(_binding(), "field:123")


# --- resolve_projection ------------------------------------------------------


def test_resolve_projection_default_excludes_spatial(con: duckdb.DuckDBPyConnection) -> None:
    _seed_well_type(con)
    binding = _binding(
        column_mapping={
            "identity.name": "name",
            "state.status": "status",
            "spatial.geometry": "geom",
        }
    )
    assert planner.resolve_projection(con, binding, None) == ["identity.name", "state.status"]


def test_resolve_projection_wildcard_includes_all_sourced_sections(
    con: duckdb.DuckDBPyConnection,
) -> None:
    _seed_well_type(con)
    binding = _binding(
        column_mapping={
            "identity.name": "name",
            "state.status": "status",
            "spatial.geometry": "geom",
        }
    )
    assert planner.resolve_projection(con, binding, ["*"]) == [
        "identity.name",
        "spatial.geometry",
        "state.status",
    ]


def test_resolve_projection_section_wildcard(con: duckdb.DuckDBPyConnection) -> None:
    _seed_well_type(con)
    binding = _binding()
    assert planner.resolve_projection(con, binding, ["state.*"]) == ["state.status"]


def test_resolve_projection_explicit_bare_field(con: duckdb.DuckDBPyConnection) -> None:
    _seed_well_type(con)
    binding = _binding()
    assert planner.resolve_projection(con, binding, ["identity.name"]) == ["identity.name"]


def test_resolve_projection_observations_field_not_supported(
    con: duckdb.DuckDBPyConnection,
) -> None:
    _seed_well_type(con)
    binding = _binding()
    with pytest.raises(FieldNotSupported):
        planner.resolve_projection(con, binding, ["observations.water_cut"])


def test_resolve_projection_relationship_field_not_supported(
    con: duckdb.DuckDBPyConnection,
) -> None:
    _seed_well_type(con)
    binding = _binding()
    with pytest.raises(FieldNotSupported):
        planner.resolve_projection(con, binding, ["relationships.field"])


def test_resolve_projection_document_field_not_supported(con: duckdb.DuckDBPyConnection) -> None:
    _seed_well_type(con)
    binding = _binding()
    with pytest.raises(FieldNotSupported):
        planner.resolve_projection(con, binding, ["documents.completion_report"])


def test_resolve_projection_derived_state_field_not_supported(
    con: duckdb.DuckDBPyConnection,
) -> None:
    _seed_well_type(con)
    binding = _binding()  # health_index is derived, not in column_mapping
    with pytest.raises(FieldNotSupported):
        planner.resolve_projection(con, binding, ["state.health_index"])


def test_resolve_projection_unknown_field_not_found(con: duckdb.DuckDBPyConnection) -> None:
    _seed_well_type(con)
    binding = _binding()
    with pytest.raises(FieldNotFound):
        planner.resolve_projection(con, binding, ["identity.nonexistent"])


# --- build_select_list --------------------------------------------------------


def test_build_select_list() -> None:
    binding = _binding()
    sql = planner.build_select_list(binding, ["identity.name", "state.status"])
    assert sql == '"id" AS "__id__", "name" AS "identity.name", (upper(status)) AS "state.status"'


# --- build_where_clause -------------------------------------------------------


def test_build_where_clause_none_filters() -> None:
    assert planner.build_where_clause(_binding(), None) == ("", [])


def test_build_where_clause_exact_match() -> None:
    sql, params = planner.build_where_clause(
        _binding(), EntityFilters(properties={"identity.name": "Well A"})
    )
    assert sql == '"name" = ?'
    assert params == ["Well A"]


@pytest.mark.parametrize(("op", "sql_op"), [("gte", ">="), ("lte", "<="), ("gt", ">"), ("lt", "<")])
def test_build_where_clause_range_operators(op: str, sql_op: str) -> None:
    binding = _binding(column_mapping={"state.depth": "depth"})
    sql, params = planner.build_where_clause(
        binding, EntityFilters(properties={"state.depth": {op: 100}})
    )
    assert sql == f'"depth" {sql_op} ?'
    assert params == [100]


def test_build_where_clause_unknown_operator_raises_value_error() -> None:
    binding = _binding(column_mapping={"state.depth": "depth"})
    with pytest.raises(ValueError, match="unknown filter operator"):
        planner.build_where_clause(binding, EntityFilters(properties={"state.depth": {"foo": 1}}))


def test_build_where_clause_unmapped_field_raises_field_not_found() -> None:
    with pytest.raises(FieldNotFound):
        planner.build_where_clause(
            _binding(), EntityFilters(properties={"identity.nonexistent": "x"})
        )


# --- build_temporal_clause -----------------------------------------------------


def test_build_temporal_clause_no_at_no_temporal_columns() -> None:
    assert planner.build_temporal_clause(_binding(), None) == ("", [])


def test_build_temporal_clause_no_at_versioned_binding_filters_live_row() -> None:
    binding = _binding(valid_from_column="valid_from", valid_to_column="valid_to")
    sql, params = planner.build_temporal_clause(binding, None)
    assert sql == '"valid_to" IS NULL'
    assert params == []


def test_build_temporal_clause_at_given_versioned_binding() -> None:
    binding = _binding(valid_from_column="valid_from", valid_to_column="valid_to")
    at = datetime(2020, 6, 1, tzinfo=UTC)
    sql, params = planner.build_temporal_clause(binding, at)
    assert sql == '"valid_from" <= ? AND ("valid_to" IS NULL OR "valid_to" > ?)'
    assert params == [at, at]


def test_build_temporal_clause_at_given_unversioned_binding_raises() -> None:
    at = datetime(2020, 6, 1, tzinfo=UTC)
    with pytest.raises(TemporalError):
        planner.build_temporal_clause(_binding(), at)


# --- query builders (string shape) --------------------------------------------


def test_build_get_entity_query_shape() -> None:
    binding = _binding()
    sql, params = planner.build_get_entity_query(
        binding, ATTACHED, ["identity.name"], "well:1", None
    )
    assert sql == (
        'SELECT "id" AS "__id__", "name" AS "identity.name" FROM db."wells" WHERE "id" = ? LIMIT 1'
    )
    assert params == ["1"]


def test_build_list_entities_query_shape() -> None:
    binding = _binding()
    sql, params = planner.build_list_entities_query(
        binding, ATTACHED, ["identity.name"], None, None, 10, 5
    )
    # Orders by the source id column on the relation (equivalent to the "__id__"
    # alias but robust to projection and consistent with the pushed ORDER BY).
    assert sql == (
        'SELECT "id" AS "__id__", "name" AS "identity.name" FROM db."wells" '
        'ORDER BY "id" LIMIT ? OFFSET ?'
    )
    assert params == [10, 5]


def test_build_list_entities_query_pushes_order_by_field() -> None:
    snow = _RecordingSnowflake()
    sql, _ = planner.build_list_entities_query(
        _order_binding(),
        snow,
        ["identity.total_price"],
        None,
        None,
        50,
        0,
        order_path="identity.total_price",
        descending=True,
    )
    # top-N by a bare source column ranks + limits server-side, id as the tiebreak.
    assert snow.pushed_sql() == (
        'SELECT * FROM "TPCH_SF1"."ORDERS" ORDER BY "O_TOTALPRICE" DESC, "O_ORDERKEY" LIMIT 50'
    )
    assert 'ORDER BY "O_TOTALPRICE" DESC, "O_ORDERKEY" LIMIT ? OFFSET ?' in sql


def test_build_count_query_shape() -> None:
    binding = _binding()
    sql, params = planner.build_count_query(binding, ATTACHED, None, None)
    # count(id_column), not count(*), so the snowflake extension has a column to
    # project (see build_count_query); equals count(*) for a non-null PK.
    assert sql == 'SELECT count("id") FROM db."wells"'
    assert params == []


def test_build_fk_lookup_query_shape() -> None:
    binding = _binding()
    sql, params = planner.build_fk_lookup_query(binding, ATTACHED, "field_id", "1")
    assert sql == 'SELECT "field_id" FROM db."wells" WHERE "id" = ?'
    assert params == ["1"]


def test_build_via_table_query_shape() -> None:
    sql, params = planner.build_via_table_query(
        ATTACHED, "well_field_link", "well_id", "field_id", "1"
    )
    assert sql == 'SELECT "field_id" FROM db."well_field_link" WHERE "well_id" = ?'
    assert params == ["1"]


# --- via_table against a real sqlite fixture (no via_table in oil_gas,
# so this is the only place that binding kind is exercised against real data)


def test_via_table_query_against_real_sqlite_fixture(tmp_path: Path) -> None:
    db_path = tmp_path / "test_data.db"
    sq = sqlite3.connect(str(db_path))
    sq.execute("CREATE TABLE well_field_link (well_id INTEGER, field_id INTEGER)")
    sq.execute("INSERT INTO well_field_link VALUES (1, 2), (1, 3)")
    sq.commit()
    sq.close()

    con = duckdb.connect(":memory:")
    try:
        con.execute("INSTALL sqlite; LOAD sqlite;")
        con.execute(f"ATTACH {str(db_path)!r} AS db (TYPE sqlite)")
        attached = CatalogAttachedConnection(alias="db")
        sql, params = planner.build_via_table_query(
            attached, "well_field_link", "well_id", "field_id", "1"
        )
        rows = con.execute(sql, params).fetchall()
        assert sorted(r[0] for r in rows) == [2, 3]
    finally:
        con.close()


# --- native pushdown rendering ----------------------------------------------


def test_native_literal_variants() -> None:
    assert planner._native_literal("a'b") == "'a''b'"
    assert planner._native_literal(200000) == "200000"
    assert planner._native_literal(None) == "NULL"
    assert (
        planner._native_literal(datetime(1998, 12, 31))
        == "CAST('1998-12-31 00:00:00' AS TIMESTAMP)"
    )
    from datetime import date

    assert planner._native_literal(date(1996, 1, 2)) == "CAST('1996-01-02' AS DATE)"


def test_native_filters_bare_column_pushes_range_and_in() -> None:
    binding = _binding(
        column_mapping={"identity.total_price": "O_TOTALPRICE", "identity.seg": "SEG"}
    )
    native, fully = planner._native_filters(
        binding,
        EntityFilters(
            properties={"identity.total_price": {"gte": 200000}, "identity.seg": ["A", "B"]}
        ),
    )
    assert fully is True
    assert native == "\"O_TOTALPRICE\" >= 200000 AND \"SEG\" IN ('A', 'B')"


def test_native_filters_expr_column_not_fully_pushable() -> None:
    # _binding()'s state.status is an expr column -> can't push (DuckDB dialect).
    native, fully = planner._native_filters(
        _binding(), EntityFilters(properties={"state.status": "ACTIVE"})
    )
    assert native == ""
    assert fully is False


# --- pushdown wired into the builders (snowflake) ---------------------------


def _order_binding(**overrides: Any) -> PrimaryBinding:
    return _binding(
        entity_type_name="Order",
        source_table="ORDERS",
        id_column="O_ORDERKEY",
        id_prefix="order:",
        column_mapping={"identity.total_price": "O_TOTALPRICE"},
        **overrides,
    )


def test_get_entity_pushes_id_predicate_and_limit_into_snowflake() -> None:
    snow = _RecordingSnowflake()
    sql, params = planner.build_get_entity_query(
        _order_binding(), snow, ["identity.total_price"], "order:12", None
    )
    # The id predicate + LIMIT 1 run in Snowflake; the outer query reads the
    # LOCAL relation the scan returned.
    assert snow.pushed_sql() == (
        'SELECT * FROM "TPCH_SF1"."ORDERS" WHERE "O_ORDERKEY" = \'12\' LIMIT 1'
    )
    assert "FROM __sf_view_1__" in sql
    # The DuckDB-side WHERE/params are unchanged — the push only narrows transfer.
    assert params == ["12"]


def test_list_entities_pushes_filter_order_and_bounded_limit() -> None:
    snow = _RecordingSnowflake()
    planner.build_list_entities_query(
        _order_binding(),
        snow,
        ["identity.total_price"],
        EntityFilters(properties={"identity.total_price": {"gte": 200000}}),
        None,
        50,
        10,
    )
    # WHERE + stable id ordering + offset+limit all run in Snowflake.
    assert snow.pushed_sql() == (
        'SELECT * FROM "TPCH_SF1"."ORDERS" WHERE "O_TOTALPRICE" >= 200000 '
        'ORDER BY "O_ORDERKEY" LIMIT 60'  # limit(50) + offset(10)
    )


def test_list_entities_expr_filter_pushes_nothing() -> None:
    # An expr-column filter can't push; the source must not cap rows before the
    # DuckDB-side filter runs, so no WHERE/ORDER BY/LIMIT reaches Snowflake — the
    # pushed scan is a bare table read.
    snow = _RecordingSnowflake()
    planner.build_list_entities_query(
        _binding(),
        snow,
        ["identity.name"],
        EntityFilters(properties={"state.status": "A"}),
        None,
        50,
        0,
    )
    assert snow.pushed_sql() == 'SELECT * FROM "TPCH_SF1"."wells"'


def test_count_pushes_count_star_into_snowflake() -> None:
    snow = _RecordingSnowflake()
    sql, params = planner.build_count_query(_order_binding(), snow, None, None)
    assert snow.pushed_sql() == 'SELECT count(*) FROM "TPCH_SF1"."ORDERS"'
    # Outer query is a straight pass-through of the pushed roll-up's local relation.
    assert sql == "SELECT * FROM __sf_view_1__"
    assert params == []


def test_count_default_connection_unchanged() -> None:
    # Regression guard: a non-pushdown connection keeps the count(id) shape.
    sql, params = planner.build_count_query(_binding(), ATTACHED, None, None)
    assert sql == 'SELECT count("id") FROM db."wells"'
    assert params == []


def test_build_table_count_query_pushes_count_into_snowflake() -> None:
    snow = _RecordingSnowflake()
    sql = planner.build_table_count_query(snow, "LINEITEM")
    assert snow.pushed_sql() == 'SELECT count(*) FROM "TPCH_SF1"."LINEITEM"'
    assert sql == "SELECT * FROM __sf_view_1__"


def test_build_table_count_query_default_connection() -> None:
    assert planner.build_table_count_query(ATTACHED, "LINEITEM") == (
        'SELECT count(*) FROM db."LINEITEM"'
    )


def test_group_count_pushes_group_by_with_filter_into_snowflake() -> None:
    snow = _RecordingSnowflake()
    binding = _order_binding()
    sql, params = planner.build_group_count_query(
        binding,
        snow,
        "identity.total_price",
        EntityFilters(properties={"identity.total_price": {"gte": 100}}),
        None,
        201,
    )
    assert snow.pushed_sql() == (
        'SELECT "O_TOTALPRICE" AS v, count(*) AS n FROM "TPCH_SF1"."ORDERS" '
        'WHERE "O_TOTALPRICE" >= 100 GROUP BY 1 ORDER BY n DESC, 1 LIMIT 201'
    )
    assert sql == "SELECT * FROM __sf_view_1__"
    assert params == []


def test_group_count_default_connection_groups_locally() -> None:
    binding = _binding(source_table="CUSTOMER", column_mapping={"identity.seg": "C_MKTSEGMENT"})
    sql, params = planner.build_group_count_query(binding, ATTACHED, "identity.seg", None, None, 50)
    assert sql == (
        'SELECT "C_MKTSEGMENT" AS v, count(*) AS n FROM db."CUSTOMER" '
        "GROUP BY 1 ORDER BY n DESC, 1 LIMIT ?"
    )
    assert params == [50]


def test_facet_values_pushes_group_by_into_snowflake() -> None:
    snow = _RecordingSnowflake()
    binding = _binding(source_table="CUSTOMER", column_mapping={"identity.seg": "C_MKTSEGMENT"})
    sql, params = planner.build_facet_values_query(binding, snow, "identity.seg", 100)
    assert snow.pushed_sql() == (
        'SELECT "C_MKTSEGMENT" AS v, count(*) AS n FROM "TPCH_SF1"."CUSTOMER" '
        "GROUP BY 1 ORDER BY n DESC, 1 LIMIT 100"
    )
    assert sql == "SELECT * FROM __sf_view_1__"
    assert params == []


def test_resolve_observation_source_pushes_entity_id_into_snowflake() -> None:
    snow = _RecordingSnowflake()
    ds = {
        "table": "LINEITEM",
        "entity_id_column": "L_SUPPKEY",
        "timestamp_column": "L_SHIPDATE",
        "value_column": "L_EXTENDEDPRICE",
    }
    from_clause, where_sql, params = planner.resolve_observation_source(
        ds, snow, "supplier:7", "7", "shipped_value"
    )
    # The entity-id predicate is pushed into Snowflake (the dominant time-series
    # win); the outer query reads the LOCAL relation the scan returned.
    assert from_clause == "__sf_view_1__"
    assert snow.pushed_sql() == 'SELECT * FROM "TPCH_SF1"."LINEITEM" WHERE "L_SUPPKEY" = \'7\''
    # DuckDB-side predicate still applied over the (now tiny) result.
    assert where_sql == '"L_SUPPKEY" = ?'
    assert params == ["7"]


def test_resolve_observation_source_default_connection_unchanged() -> None:
    ds = {
        "table": "LINEITEM",
        "entity_id_column": "L_SUPPKEY",
        "timestamp_column": "L_SHIPDATE",
        "value_column": "L_EXTENDEDPRICE",
    }
    from_clause, where_sql, params = planner.resolve_observation_source(
        ds, ATTACHED, "supplier:7", "7", "shipped_value"
    )
    assert from_clause == 'db."LINEITEM"'
    assert where_sql == '"L_SUPPKEY" = ?'
    assert params == ["7"]


# --- bulk node/edge scans push projection (henosis sync) --------------------


def test_node_scan_pushes_id_projection_into_snowflake() -> None:
    snow = _RecordingSnowflake()
    sql = planner.build_node_scan_query(_order_binding(), snow)
    # Only the id column is transferred, not the whole (wide) fact table.
    assert snow.pushed_sql() == 'SELECT "O_ORDERKEY" FROM "TPCH_SF1"."ORDERS"'
    assert sql == 'SELECT "O_ORDERKEY" FROM __sf_view_1__'


def test_fk_edge_scan_pushes_two_columns_and_null_filter_into_snowflake() -> None:
    snow = _RecordingSnowflake()
    sql = planner.build_fk_edge_scan_query(_order_binding(), snow, "O_CUSTKEY")
    assert snow.pushed_sql() == (
        'SELECT "O_ORDERKEY", "O_CUSTKEY" FROM "TPCH_SF1"."ORDERS" WHERE "O_CUSTKEY" IS NOT NULL'
    )
    # The outer query re-applies the projection + null filter over the local relation.
    assert sql == (
        'SELECT "O_ORDERKEY", "O_CUSTKEY" FROM __sf_view_1__ WHERE "O_CUSTKEY" IS NOT NULL'
    )


def test_via_edge_scan_pushes_two_columns_and_null_filters_into_snowflake() -> None:
    snow = _RecordingSnowflake()
    planner.build_via_edge_scan_query(snow, "ORDERS", "O_CUSTKEY", "O_ORDERKEY")
    assert snow.pushed_sql() == (
        'SELECT "O_CUSTKEY", "O_ORDERKEY" FROM "TPCH_SF1"."ORDERS" '
        'WHERE "O_CUSTKEY" IS NOT NULL AND "O_ORDERKEY" IS NOT NULL'
    )


# --- per-id relationship / history / derived-Form-B pushdown ----------------


def test_fk_lookup_pushes_id_predicate_into_snowflake() -> None:
    snow = _RecordingSnowflake()
    sql, params = planner.build_fk_lookup_query(_order_binding(), snow, "O_CUSTKEY", "12")
    # Only this entity's row transfers; the outer WHERE re-applies the predicate.
    assert snow.pushed_sql() == 'SELECT * FROM "TPCH_SF1"."ORDERS" WHERE "O_ORDERKEY" = \'12\''
    assert sql == 'SELECT "O_CUSTKEY" FROM __sf_view_1__ WHERE "O_ORDERKEY" = ?'
    assert params == ["12"]


def test_via_table_pushes_from_predicate_into_snowflake() -> None:
    snow = _RecordingSnowflake()
    sql, params = planner.build_via_table_query(snow, "ORDERS", "O_CUSTKEY", "O_ORDERKEY", "7")
    assert snow.pushed_sql() == 'SELECT * FROM "TPCH_SF1"."ORDERS" WHERE "O_CUSTKEY" = \'7\''
    assert sql == 'SELECT "O_ORDERKEY" FROM __sf_view_1__ WHERE "O_CUSTKEY" = ?'
    assert params == ["7"]


def test_derived_form_b_pushes_fk_predicate_into_snowflake() -> None:
    snow = _RecordingSnowflake()
    sql, _ = planner.build_derived_form_b_query(
        snow, "INTERVENTIONS", "WELL_ID", "arlen-12", '"OCCURRED_AT"', "", "30d", 0
    )
    assert snow.pushed_sql() == (
        'SELECT * FROM "TPCH_SF1"."INTERVENTIONS" WHERE "WELL_ID" = \'arlen-12\''
    )
    assert "FROM __sf_view_1__ WHERE" in sql


def test_derived_form_b_sums_a_field_without_window() -> None:
    sql, params = planner.build_derived_form_b_query(
        ATTACHED,
        "flights",
        "aircraft_id",
        "Q-A",
        None,
        "\"status\" = 'at_risk'",
        None,
        0,
        "sum",
        '"passengers"',
    )
    assert sql.startswith('SELECT COALESCE(SUM("passengers"), ?) AS value FROM db."flights"')
    assert "TIMESTAMP" not in sql
    assert params == [0, "Q-A"]


def test_entity_history_pushes_id_predicate_into_snowflake() -> None:
    snow = _RecordingSnowflake()
    binding = _order_binding(valid_from_column="VF", valid_to_column="VT")
    planner.build_entity_history_query(
        binding,
        snow,
        ["identity.total_price"],
        "monthly",
        datetime(2020, 1, 1),
        datetime(2020, 6, 1),
        "12",
    )
    assert snow.pushed_sql() == 'SELECT * FROM "TPCH_SF1"."ORDERS" WHERE "O_ORDERKEY" = \'12\''


def test_fk_lookup_default_connection_reads_whole_table() -> None:
    # Non-pushdown connection: scan() ignores the pushdown, so the SQL is the
    # plain full-table read the outer WHERE filters (behaviour unchanged).
    sql, params = planner.build_fk_lookup_query(_binding(), ATTACHED, "field_id", "1")
    assert sql == 'SELECT "field_id" FROM db."wells" WHERE "id" = ?'
    assert params == ["1"]


def test_node_scan_default_connection_reads_whole_table() -> None:
    # A non-pushdown connection ignores the pushdown: the whole table is the
    # source and the outer SELECT does the projection (behaviour unchanged).
    assert planner.build_node_scan_query(_binding(), ATTACHED) == 'SELECT "id" FROM db."wells"'


def test_derived_form_b_grouped_query_aggregates_every_fk() -> None:
    sql, params = planner.build_derived_form_b_grouped_query(
        ATTACHED, "flights", "aircraft_id", None, "\"status\" = 'at_risk'", None, "sum", '"pax"'
    )
    assert sql == (
        'SELECT CAST("aircraft_id" AS VARCHAR) AS fk, SUM("pax") AS value FROM db."flights" '
        'WHERE "aircraft_id" IS NOT NULL AND ("status" = \'at_risk\') GROUP BY "aircraft_id"'
    )
    assert params == []


def test_window_stats_pushes_the_whole_aggregate_to_a_pushdown_source() -> None:
    sf = _RecordingSnowflake()
    ds = {
        "table": "obs",
        "entity_id_column": "well_id",
        "timestamp_column": "t",
        "value_column": "v",
    }
    start, end = datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 31, tzinfo=UTC)
    sql, params = planner.build_window_stats_table_batch_query(ds, sf, ["1", "2"], start, end)
    assert sql == "SELECT * FROM __sf_view_1__" and params == []
    assert sf.pushed_sql() == (
        'SELECT "well_id", avg("v"), min("v"), max("v"), sum("v"), count("v") '
        'FROM "TPCH_SF1"."obs" WHERE "well_id" IN (\'1\', \'2\') '
        "AND \"t\" >= CAST('2026-01-01 00:00:00' AS TIMESTAMP) "
        "AND \"t\" <= CAST('2026-01-31 00:00:00' AS TIMESTAMP) GROUP BY \"well_id\""
    )


def test_window_stats_groups_in_duckdb_for_other_sources() -> None:
    ds = {
        "table": "obs",
        "entity_id_column": "well_id",
        "timestamp_column": "t",
        "value_column": "v",
    }
    start, end = datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 31, tzinfo=UTC)
    sql, params = planner.build_window_stats_table_batch_query(ds, ATTACHED, ["1"], start, end)
    assert "\"well_id\" IN ('1')" in sql and params == [start, end]
