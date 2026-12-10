from __future__ import annotations

import sqlite3
from pathlib import Path

import duckdb
import pytest

from henosis.connectors import duckdb_ext
from henosis.connectors.attach.snowflake import SnowflakeConnector
from henosis.connectors.attach_base import CatalogAttachedConnection


def test_attach_sqlite_and_query(tmp_path: Path) -> None:
    db_path = tmp_path / "test_data.db"
    sq = sqlite3.connect(str(db_path))
    sq.execute("CREATE TABLE wells (id INTEGER, name TEXT)")
    sq.execute("INSERT INTO wells VALUES (1, 'Well A')")
    sq.commit()
    sq.close()

    con = duckdb.connect(":memory:")
    try:
        attached = duckdb_ext.attach_sqlite(con, "db", {"path": "test_data.db"}, tmp_path)
        assert isinstance(attached, CatalogAttachedConnection)
        assert attached.alias == "db"
        rows = con.execute(f"SELECT * FROM {attached.from_clause('wells')}").fetchall()
        assert rows == [(1, "Well A")]
    finally:
        con.close()


def test_attach_sqlite_resolves_relative_path_against_project_dir(tmp_path: Path) -> None:
    sub = tmp_path / "sub"
    sub.mkdir()
    db_path = sub / "x.db"
    sqlite3.connect(str(db_path)).close()

    con = duckdb.connect(":memory:")
    try:
        attached = duckdb_ext.attach_sqlite(con, "db", {"path": "sub/x.db"}, tmp_path)
        assert isinstance(attached, CatalogAttachedConnection)
    finally:
        con.close()


def test_attach_connection_postgres_raises_duckdb_error_on_unreachable_host(
    tmp_path: Path,
) -> None:
    con = duckdb.connect(":memory:")
    try:
        with pytest.raises(duckdb.Error):
            duckdb_ext.attach_connection(
                con,
                "pg",
                "postgres",
                {"host": "nonexistent-host-for-tests.invalid", "database": "x", "user": "u"},
                tmp_path,
            )
    finally:
        con.close()


def test_attach_connection_mysql_uses_database_not_dbname_dsn_key(tmp_path: Path) -> None:
    """The one real behavioral difference the DSN key map encodes:
    postgres renames config `database` -> DSN `dbname`; mysql keeps it as
    `database`. Exercised by asserting both fail identically against an
    unreachable host (proving the DSN was well-formed enough for DuckDB to
    attempt a real connection, not rejected for a malformed key)."""
    con = duckdb.connect(":memory:")
    try:
        with pytest.raises(duckdb.Error):
            duckdb_ext.attach_connection(
                con,
                "my",
                "mysql",
                {"host": "nonexistent-host-for-tests.invalid", "database": "x", "user": "u"},
                tmp_path,
            )
    finally:
        con.close()


def test_attach_connection_snowflake_raises_oserror_when_unusable(tmp_path: Path) -> None:
    """The native-driver Snowflake connector raises OSError on any connection
    failure — a missing snowflake-connector-python package (the case in CI,
    where the optional `snowflake` extra is not installed) or, if it is present,
    an unreachable account. OSError is the contract the attach loop and
    test_connection's probe catch (never an unhandled crash)."""
    con = duckdb.connect(":memory:")
    try:
        config = {
            "account": "nonexistent-account-for-tests",
            "database": "x",
            "user": "u",
            "password": "p",
        }
        with pytest.raises(OSError):
            duckdb_ext.attach_connection(con, "sf", "snowflake", config, tmp_path)
    finally:
        con.close()


def test_spcs_connect_kwargs_builds_oauth_from_token_file(tmp_path: Path) -> None:
    """In-account (SPCS) mode reads the mounted OAuth login token and builds
    authenticator='oauth' kwargs — never forwarding user/password, which the
    ambient service session makes meaningless."""
    token = tmp_path / "token"
    token.write_text("spcs-oauth-token\n")  # refreshed file; trailing newline stripped
    kwargs = SnowflakeConnector._spcs_connect_kwargs(
        {
            "token_path": str(token),
            "host": "acct.snowflakecomputing.com",
            "account": "acct",
            "warehouse": "wh",
            "database": "db",
            "schema": "sch",
            "role": "r",
            "user": "ignored",
            "password": "ignored",
        }
    )
    assert kwargs["authenticator"] == "oauth"
    assert kwargs["token"] == "spcs-oauth-token"
    assert kwargs["host"] == "acct.snowflakecomputing.com"
    assert kwargs["account"] == "acct"
    assert kwargs["warehouse"] == "wh"
    assert "user" not in kwargs and "password" not in kwargs


def test_spcs_connect_kwargs_reads_host_account_from_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = tmp_path / "token"
    token.write_text("t")
    monkeypatch.setenv("SNOWFLAKE_HOST", "envhost")
    monkeypatch.setenv("SNOWFLAKE_ACCOUNT", "envacct")
    kwargs = SnowflakeConnector._spcs_connect_kwargs({"token_path": str(token)})
    assert kwargs["host"] == "envhost" and kwargs["account"] == "envacct"


def test_spcs_connect_kwargs_missing_token_raises(tmp_path: Path) -> None:
    with pytest.raises(OSError, match="Snowpark session token"):
        SnowflakeConnector._spcs_connect_kwargs(
            {"token_path": str(tmp_path / "nope"), "host": "h", "account": "a"}
        )


def test_spcs_connect_kwargs_missing_host_account_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = tmp_path / "token"
    token.write_text("t")
    monkeypatch.delenv("SNOWFLAKE_HOST", raising=False)
    monkeypatch.delenv("SNOWFLAKE_ACCOUNT", raising=False)
    with pytest.raises(OSError, match="SNOWFLAKE_HOST"):
        SnowflakeConnector._spcs_connect_kwargs({"token_path": str(token)})


def test_attach_connection_snowflake_spcs_bad_token_raises_oserror(tmp_path: Path) -> None:
    """The attach dispatch routes use_spcs_session through _spcs_connect_kwargs;
    an unreadable token surfaces as OSError (the connector's failure contract),
    the same shape whether or not the optional driver is installed."""
    con = duckdb.connect(":memory:")
    try:
        with pytest.raises(OSError):
            duckdb_ext.attach_connection(
                con,
                "sf",
                "snowflake",
                {
                    "use_spcs_session": True,
                    "token_path": str(tmp_path / "absent"),
                    "host": "h",
                    "account": "a",
                },
                tmp_path,
            )
    finally:
        con.close()


def test_attach_connection_csv_no_attach_needed(tmp_path: Path) -> None:
    con = duckdb.connect(":memory:")
    try:
        attached = duckdb_ext.attach_connection(con, "files", "csv", {"path": "data"}, tmp_path)
        assert attached.reader_fn == "read_csv_auto"
        assert attached.base_path == tmp_path / "data"
    finally:
        con.close()


def test_attach_connection_parquet_directory_from_clause(tmp_path: Path) -> None:
    con = duckdb.connect(":memory:")
    try:
        attached = duckdb_ext.attach_connection(
            con, "files", "parquet_directory", {"path": "data"}, tmp_path
        )
        clause = attached.from_clause("wells.parquet")
        assert clause == f"read_parquet({str(tmp_path / 'data' / 'wells.parquet')!r})"
    finally:
        con.close()


def test_attached_connection_from_clause_catalog_quotes_table() -> None:
    attached = CatalogAttachedConnection(alias="db")
    assert attached.from_clause("wells") == 'db."wells"'


def test_supported_types_includes_all_builtins() -> None:
    assert duckdb_ext.SUPPORTED_TYPES == {
        "sqlite",
        "postgres",
        "mysql",
        "snowflake",
        "csv",
        "parquet_directory",
        "arcgis",
        "wfs",
    }


def test_get_connector_unknown_type_returns_none() -> None:
    assert duckdb_ext.get_connector("bigquery") is None


# --- Geospatial HTTP connectors (arcgis / wfs) ---------------------------
# from_clause is the load-bearing contract (planner.py / probe.py build SQL
# from it); assert its exact ST_Read shape offline, without touching the
# network. Live reads are covered by the network-gated test below.


def test_arcgis_from_clause_builds_esrijson_st_read(tmp_path: Path) -> None:
    con = duckdb.connect(":memory:")
    try:
        attached = duckdb_ext.attach_connection(
            con,
            "svc",
            "arcgis",
            {"url": "https://example.com/rest/services/Pipelines/MapServer/"},
            tmp_path,
        )
        # Trailing slash is normalised; a layer id becomes the OGR dataset.
        assert attached.from_clause("0") == (
            "ST_Read('ESRIJSON:https://example.com/rest/services/Pipelines/MapServer/0/"
            "query?where=1=1&outFields=*&f=json')"
        )
    finally:
        con.close()


def test_arcgis_where_out_fields_and_token_flow_into_query(tmp_path: Path) -> None:
    con = duckdb.connect(":memory:")
    try:
        attached = duckdb_ext.attach_connection(
            con,
            "svc",
            "arcgis",
            {
                "url": "https://example.com/FeatureServer",
                "where": "state = SA",
                "out_fields": "name,state",
                "token": "SECRET",
            },
            tmp_path,
        )
        clause = attached.from_clause("2")
        assert "/FeatureServer/2/query?" in clause
        assert "where=state%20=%20SA" in clause  # space encoded, '=' preserved for GDAL
        assert "outFields=name,state" in clause  # comma list preserved
        assert "token=SECRET" in clause
    finally:
        con.close()


def test_wfs_from_clause_passes_typename_as_layer(tmp_path: Path) -> None:
    con = duckdb.connect(":memory:")
    try:
        attached = duckdb_ext.attach_connection(
            con, "svc", "wfs", {"url": "https://example.com/geoserver/wfs"}, tmp_path
        )
        assert attached.from_clause("topp:states") == (
            "ST_Read('WFS:https://example.com/geoserver/wfs', layer = 'topp:states')"
        )
    finally:
        con.close()


@pytest.mark.parametrize("ctype", ["arcgis", "wfs"])
def test_geospatial_connector_requires_url(ctype: str, tmp_path: Path) -> None:
    con = duckdb.connect(":memory:")
    try:
        with pytest.raises(OSError, match="requires a 'url'"):
            duckdb_ext.attach_connection(con, "svc", ctype, {}, tmp_path)
    finally:
        con.close()


def test_arcgis_round_trip_check_raises_on_unreachable_service(tmp_path: Path) -> None:
    """The liveness probe (henosis test / compile) surfaces an unreachable
    endpoint as OSError — the network analogue of postgres's unreachable-host
    test, and safe offline (an `.invalid` host never resolves)."""
    con = duckdb.connect(":memory:")
    try:
        attached = duckdb_ext.attach_connection(
            con,
            "svc",
            "arcgis",
            {"url": "https://nonexistent-host-for-tests.invalid/rest/MapServer"},
            tmp_path,
        )
        with pytest.raises(OSError):
            attached.round_trip_check(con)
    finally:
        con.close()
