from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from henosis.connectors import registry
from henosis.engine.types import ConnectionNotFound
from henosis.ontology import store


@pytest.fixture
def con(tmp_path: Path):
    connection = store.open_store(store.default_ontology_path(tmp_path))
    store.rebuild_ontology_schema(connection)
    store.insert_project_settings(connection, store.ProjectSettingsRow())
    yield connection
    connection.close()


def test_test_connection_ok_against_real_sqlite(tmp_path: Path, con) -> None:
    db_path = tmp_path / "test_data.db"
    sq = sqlite3.connect(str(db_path))
    sq.execute("CREATE TABLE wells (id INTEGER)")
    sq.commit()
    sq.close()
    store.insert_connection(con, store.ConnectionRow("db", "sqlite", {"path": "test_data.db"}))

    result = registry.test_connection(con, tmp_path, "db")
    assert result.ok is True
    assert result.connection_type == "sqlite"
    assert result.message == "ok"
    assert result.latency_ms >= 0


def test_test_connection_unknown_name_raises(tmp_path: Path, con) -> None:
    with pytest.raises(ConnectionNotFound):
        registry.test_connection(con, tmp_path, "nonexistent")


def test_test_connection_no_registered_connector_returns_not_ok(tmp_path: Path, con) -> None:
    store.insert_connection(con, store.ConnectionRow("bq", "bigquery", {"project": "x"}))

    result = registry.test_connection(con, tmp_path, "bq")
    assert result.ok is False
    assert "no connector registered" in result.message


def test_test_connection_missing_credential_returns_not_ok(tmp_path: Path, con) -> None:
    store.insert_connection(
        con,
        store.ConnectionRow("db", "sqlite", {"path": "${HENOSIS_TEST_MISSING_CONNTEST_VAR}"}),
    )

    result = registry.test_connection(con, tmp_path, "db")
    assert result.ok is False
    assert "HENOSIS_TEST_MISSING_CONNTEST_VAR" in result.message


def test_test_connection_postgres_unreachable_host_is_redacted(
    tmp_path: Path, con, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HENOSIS_TEST_CONNTEST_PG_PW", "SUPERSECRET789")
    store.insert_connection(
        con,
        store.ConnectionRow(
            "pg",
            "postgres",
            {
                "host": "nonexistent-host-for-tests.invalid",
                "database": "x",
                "user": "u",
                "password": "${HENOSIS_TEST_CONNTEST_PG_PW}",
            },
        ),
    )

    result = registry.test_connection(con, tmp_path, "pg")
    assert result.ok is False
    assert "SUPERSECRET789" not in result.message
    assert "see server logs" in result.message


def test_test_connection_file_glob_shape_checks_base_path(tmp_path: Path, con) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    store.insert_connection(
        con, store.ConnectionRow("files", "parquet_directory", {"path": "data"})
    )

    assert registry.test_connection(con, tmp_path, "files").ok is True

    store.insert_connection(
        con, store.ConnectionRow("missing_files", "parquet_directory", {"path": "does_not_exist"})
    )
    result = registry.test_connection(con, tmp_path, "missing_files")
    assert result.ok is False
    assert "does not exist" in result.message


def test_test_connection_never_touches_a_second_call(tmp_path: Path, con) -> None:
    """Each call opens/closes its own throwaway connection — calling twice
    in a row must not error or leak state."""
    db_path = tmp_path / "test_data.db"
    sqlite3.connect(str(db_path)).close()
    store.insert_connection(con, store.ConnectionRow("db", "sqlite", {"path": "test_data.db"}))

    assert registry.test_connection(con, tmp_path, "db").ok is True
    assert registry.test_connection(con, tmp_path, "db").ok is True


def test_file_freshness_reports_newest_file_under_a_directory(tmp_path):
    import os

    from henosis.connectors.registry import file_freshness

    (tmp_path / "obs" / "a").mkdir(parents=True)
    old, new = tmp_path / "obs" / "a" / "x.parquet", tmp_path / "obs" / "y.parquet"
    old.write_bytes(b"1")
    new.write_bytes(b"2")
    os.utime(old, (1_700_000_000, 1_700_000_000))
    os.utime(new, (1_800_000_000, 1_800_000_000))
    assert file_freshness({"path": "obs/"}, tmp_path) == ("obs/", "2027-01-15T08:00:00+00:00")


def test_file_freshness_skips_non_file_sources(tmp_path):
    from henosis.connectors.registry import file_freshness

    assert file_freshness({"host": "db"}, tmp_path) == (None, None)
    assert file_freshness({"path": "s3://bucket/x"}, tmp_path) == (None, None)
    assert file_freshness({"path": "missing.db"}, tmp_path) == ("missing.db", None)
