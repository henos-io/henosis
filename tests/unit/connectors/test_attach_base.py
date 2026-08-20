from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import pytest

from henosis.connectors import attach_base
from henosis.connectors.attach_base import (
    CatalogAttachedConnection,
    DsnKey,
    DuckDBAttachConnector,
    FileGlobAttachedConnection,
    ScanPushdown,
    build_dsn_attach_sql,
    build_registry,
)
from henosis.connectors.duckdb_ext import (
    SnowflakeAttachedConnection,
    render_snowflake_scan_sql,
)


class _FakeCursor:
    """Records the SQL it is handed and returns a fixed Arrow table — stands in
    for a snowflake-connector-python cursor so the fetch-and-register round trip
    is exercised without a live warehouse."""

    def __init__(self, session: _FakeSnowflakeSession) -> None:
        self._session = session

    def execute(self, sql: str) -> _FakeCursor:
        self._session.executed.append(sql)
        return self

    def fetch_arrow_all(self, force_return_table: bool = False) -> Any:
        return self._session.table

    def close(self) -> None:
        self._session.closed_cursors += 1


class _FakeSnowflakeSession:
    def __init__(self, table: Any) -> None:
        self.table = table
        self.executed: list[str] = []
        self.closed = False
        self.closed_cursors = 0

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self)

    def close(self) -> None:
        self.closed = True


def test_catalog_attached_connection_from_clause_quotes_table() -> None:
    attached = CatalogAttachedConnection(alias="db")
    assert attached.from_clause("wells") == 'db."wells"'


def test_catalog_attached_connection_from_clause_three_part_with_schema() -> None:
    # Regression: a multi-schema catalog (Snowflake) must qualify the schema,
    # else a two-part alias.table resolves against the empty default schema
    # `main`. See CatalogAttachedConnection.schema / the snowflake connector.
    attached = CatalogAttachedConnection(alias="tpch", schema="TPCH_SF1")
    assert attached.from_clause("CUSTOMER") == 'tpch."TPCH_SF1"."CUSTOMER"'


def test_scan_default_ignores_pushdown_and_returns_from_clause() -> None:
    # A non-pushdown connection (postgres/mysql push predicates natively; files
    # are local) treats scan() as from_clause — the pushdown is a no-op, so the
    # existing DuckDB-side WHERE/LIMIT still does the filtering.
    attached = CatalogAttachedConnection(alias="db", schema="TPCH_SF1")
    assert attached.pushes_down is False
    assert attached.scan("CUSTOMER") == 'db."TPCH_SF1"."CUSTOMER"'
    assert (
        attached.scan("CUSTOMER", ScanPushdown(where='"x" = 1', limit=5))
        == 'db."TPCH_SF1"."CUSTOMER"'
    )


def test_render_snowflake_scan_sql_no_pushdown_is_full_table() -> None:
    assert render_snowflake_scan_sql("TPCH_SF1", "ORDERS", None) == (
        'SELECT * FROM "TPCH_SF1"."ORDERS"'
    )


def test_render_snowflake_scan_sql_without_schema_is_bare_table() -> None:
    assert render_snowflake_scan_sql(None, "ORDERS", None) == 'SELECT * FROM "ORDERS"'


def test_render_snowflake_scan_sql_predicate_and_limit() -> None:
    # Literals are already inlined by the planner (a native session binds no
    # DuckDB params) and the table is schema-qualified as Snowflake sees it.
    sql = render_snowflake_scan_sql(
        "TPCH_SF1", "ORDERS", ScanPushdown(where='"O_ORDERKEY" = \'12\'', limit=1)
    )
    assert sql == "SELECT * FROM \"TPCH_SF1\".\"ORDERS\" WHERE \"O_ORDERKEY\" = '12' LIMIT 1"


def test_render_snowflake_scan_sql_group_by_order_and_projection() -> None:
    sql = render_snowflake_scan_sql(
        "TPCH_SF1",
        "CUSTOMER",
        ScanPushdown(
            select='"C_MKTSEGMENT" AS v, count(*) AS n',
            group_by="1",
            order_by="n DESC, 1",
            limit=100,
        ),
    )
    assert sql == (
        'SELECT "C_MKTSEGMENT" AS v, count(*) AS n FROM "TPCH_SF1"."CUSTOMER" '
        "GROUP BY 1 ORDER BY n DESC, 1 LIMIT 100"
    )


def test_snowflake_scan_runs_native_sql_and_registers_local_relation() -> None:
    import pyarrow as pa

    con = duckdb.connect(":memory:")
    try:
        tbl = pa.table({"O_ORDERKEY": [12], "O_TOTALPRICE": [173665.47]})
        sf = _FakeSnowflakeSession(tbl)
        attached = SnowflakeAttachedConnection(con=con, sf=sf, schema="TPCH_SF1")
        assert attached.pushes_down is True

        view = attached.scan("ORDERS", ScanPushdown(where='"O_ORDERKEY" = 12', limit=1))

        # The pushed native SQL ran in the (fake) warehouse — never through DuckDB.
        assert sf.executed == [
            'SELECT * FROM "TPCH_SF1"."ORDERS" WHERE "O_ORDERKEY" = 12 LIMIT 1'
        ]
        # …and the planner's outer query reads the LOCAL registered relation,
        # with Snowflake's own (uppercase) column names preserved through Arrow.
        rows = con.execute(f'SELECT "O_ORDERKEY", "O_TOTALPRICE" FROM {view}').fetchall()
        assert rows == [(12, 173665.47)]
    finally:
        con.close()


def test_snowflake_from_clause_materializes_whole_table_once() -> None:
    import pyarrow as pa

    con = duckdb.connect(":memory:")
    try:
        sf = _FakeSnowflakeSession(pa.table({"id": [1, 2]}))
        attached = SnowflakeAttachedConnection(con=con, sf=sf)  # no schema -> bare table
        first = attached.from_clause("ORDERS")
        second = attached.from_clause("ORDERS")
        assert first == second  # cached: a single full-table fetch is reused
        assert sf.executed == ['SELECT * FROM "ORDERS"']
    finally:
        con.close()


def test_snowflake_close_unregisters_views_and_closes_session() -> None:
    import pyarrow as pa

    con = duckdb.connect(":memory:")
    try:
        sf = _FakeSnowflakeSession(pa.table({"id": [1]}))
        attached = SnowflakeAttachedConnection(con=con, sf=sf)
        view = attached.scan("ORDERS", ScanPushdown(where='"id" = 1'))
        attached.close()
        assert sf.closed is True
        with pytest.raises(duckdb.Error):  # the registered relation is gone
            con.execute(f"SELECT * FROM {view}")
    finally:
        con.close()


def test_snowflake_round_trip_check_wraps_driver_error_as_oserror() -> None:
    class _BoomSession:
        def cursor(self) -> Any:
            raise RuntimeError("no route to host")

        def close(self) -> None:
            pass

    con = duckdb.connect(":memory:")
    try:
        attached = SnowflakeAttachedConnection(con=con, sf=_BoomSession())
        with pytest.raises(OSError):
            attached.round_trip_check(con)
    finally:
        con.close()


def test_catalog_attached_connection_round_trip_check_queries_duckdb_tables(tmp_path: Path) -> None:
    con = duckdb.connect(":memory:")
    try:
        con.execute("ATTACH ':memory:' AS other")
        con.execute("CREATE TABLE other.wells (id INTEGER)")
        CatalogAttachedConnection(alias="other").round_trip_check(con)
    finally:
        con.close()


def test_file_glob_attached_connection_from_clause_resolves_relative_path(tmp_path: Path) -> None:
    attached = FileGlobAttachedConnection(reader_fn="read_parquet", base_path=tmp_path)
    expected = f"read_parquet({str(tmp_path / 'wells.parquet')!r})"
    assert attached.from_clause("wells.parquet") == expected


def test_file_glob_attached_connection_round_trip_check_raises_when_path_missing(
    tmp_path: Path,
) -> None:
    attached = FileGlobAttachedConnection(reader_fn="read_csv_auto", base_path=tmp_path / "missing")
    with pytest.raises(OSError):
        attached.round_trip_check(duckdb.connect(":memory:"))


def test_file_glob_attached_connection_round_trip_check_passes_when_path_exists(
    tmp_path: Path,
) -> None:
    attached = FileGlobAttachedConnection(reader_fn="read_csv_auto", base_path=tmp_path)
    attached.round_trip_check(duckdb.connect(":memory:"))  # no raise


def test_build_dsn_attach_sql_renames_config_key_for_dsn() -> None:
    install_sql, attach_sql = build_dsn_attach_sql(
        "postgres",
        "POSTGRES",
        (DsnKey("host", "host"), DsnKey("database", "dbname")),
        "pg",
        {"host": "h", "database": "d"},
    )
    assert install_sql == "INSTALL postgres; LOAD postgres;"
    assert attach_sql == "ATTACH IF NOT EXISTS 'host=h dbname=d' AS pg (TYPE POSTGRES)"


def test_build_dsn_attach_sql_supports_install_from_and_attach_options() -> None:
    _, attach_sql = build_dsn_attach_sql(
        "snowflake",
        "SNOWFLAKE",
        (DsnKey("account", "account"),),
        "sf",
        {"account": "a"},
        install_from="community",
        attach_options="READ_ONLY",
    )
    assert attach_sql == "ATTACH IF NOT EXISTS 'account=a' AS sf (TYPE SNOWFLAKE, READ_ONLY)"


def test_build_dsn_attach_sql_semicolon_separator() -> None:
    # Regression: DuckDB's snowflake extension parses a SEMICOLON-separated DSN,
    # not the space-separated libpq form; the space form yields Snowflake's
    # "260001: user is empty" because everything after the first pair mis-parses.
    _, attach_sql = build_dsn_attach_sql(
        "snowflake",
        "SNOWFLAKE",
        (DsnKey("account", "account"), DsnKey("user", "user"), DsnKey("password", "password")),
        "sf",
        {"account": "a", "user": "u", "password": "p"},
        install_from="community",
        attach_options="READ_ONLY",
        dsn_separator=";",
    )
    assert attach_sql == (
        "ATTACH IF NOT EXISTS 'account=a;user=u;password=p' AS sf (TYPE SNOWFLAKE, READ_ONLY)"
    )


class _FakeConnector(DuckDBAttachConnector):
    type_name = "fake"

    def __init__(self) -> None:
        self.attach_calls: list[tuple[str, dict[str, Any]]] = []

    def attach(self, con, alias, config, project_dir):  # noqa: ANN001
        self.attach_calls.append((alias, config))
        return CatalogAttachedConnection(alias=alias)


def test_default_probe_calls_attach_then_round_trip_check(tmp_path: Path) -> None:
    con = duckdb.connect(":memory:")
    try:
        con.execute("ATTACH ':memory:' AS fakealias")
        connector = _FakeConnector()
        connector.probe(con, "fakealias", {}, tmp_path)
        assert connector.attach_calls == [("fakealias", {})]
    finally:
        con.close()


class _FakeEntryPoint:
    def __init__(self, name: str, cls: type[DuckDBAttachConnector]) -> None:
        self.name = name
        self._cls = cls

    def load(self) -> type[DuckDBAttachConnector]:
        return self._cls


def test_build_registry_merges_entry_point_connectors(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        attach_base, "entry_points", lambda group: [_FakeEntryPoint("thirdparty", _FakeConnector)]
    )
    registry = build_registry({"builtin": _FakeConnector()})
    assert set(registry) == {"builtin", "thirdparty"}
    assert isinstance(registry["thirdparty"], _FakeConnector)


def test_build_registry_entry_point_wins_on_name_collision(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class _OtherFakeConnector(DuckDBAttachConnector):
        type_name = "fake"

        def attach(self, con, alias, config, project_dir):  # noqa: ANN001
            raise NotImplementedError

    monkeypatch.setattr(
        attach_base, "entry_points", lambda group: [_FakeEntryPoint("fake", _OtherFakeConnector)]
    )
    builtin_instance = _FakeConnector()
    with caplog.at_level("WARNING"):
        registry = build_registry({"fake": builtin_instance})
    assert isinstance(registry["fake"], _OtherFakeConnector)
    assert "overrides the built-in" in caplog.text
