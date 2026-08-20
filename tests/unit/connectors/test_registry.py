from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from henosis.connectors import registry
from henosis.engine.types import ConnectorError
from henosis.ontology import store


@pytest.fixture
def con(tmp_path: Path):
    connection = store.open_store(store.default_ontology_path(tmp_path))
    store.rebuild_ontology_schema(connection)
    yield connection
    connection.close()


def test_attach_all_connections_sqlite(tmp_path: Path, con) -> None:
    db_path = tmp_path / "test_data.db"
    sq = sqlite3.connect(str(db_path))
    sq.execute("CREATE TABLE wells (id INTEGER)")
    sq.commit()
    sq.close()

    store.insert_project_settings(con, store.ProjectSettingsRow())
    store.insert_connection(con, store.ConnectionRow("db", "sqlite", {"path": "test_data.db"}))

    attached = registry.attach_all_connections(con, tmp_path)
    from_clause = attached["db"].from_clause("wells")
    assert con.execute(f"SELECT count(*) FROM {from_clause}").fetchone() == (0,)


def test_attach_all_connections_unsupported_type_raises(tmp_path: Path, con) -> None:
    store.insert_project_settings(con, store.ProjectSettingsRow())
    store.insert_connection(con, store.ConnectionRow("bq", "bigquery", {"project": "x"}))

    with pytest.raises(ConnectorError, match="unsupported"):
        registry.attach_all_connections(con, tmp_path)


def test_attach_all_connections_missing_credential_raises(tmp_path: Path, con) -> None:
    store.insert_project_settings(con, store.ProjectSettingsRow())
    store.insert_connection(
        con,
        store.ConnectionRow(
            "pg",
            "postgres",
            {"host": "h", "database": "x", "user": "u", "password": "${HENOSIS_TEST_MISSING_XYZ}"},
        ),
    )

    with pytest.raises(ConnectorError, match="credentials"):
        registry.attach_all_connections(con, tmp_path)


def test_attach_all_connections_postgres_error_is_redacted(
    tmp_path: Path, con, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HENOSIS_TEST_PG_PW", "SUPERSECRET123")
    store.insert_project_settings(con, store.ProjectSettingsRow())
    store.insert_connection(
        con,
        store.ConnectionRow(
            "pg",
            "postgres",
            {
                "host": "nonexistent-host-for-tests.invalid",
                "database": "x",
                "user": "u",
                "password": "${HENOSIS_TEST_PG_PW}",
            },
        ),
    )

    with pytest.raises(ConnectorError) as exc_info:
        registry.attach_all_connections(con, tmp_path)
    assert "SUPERSECRET123" not in str(exc_info.value)
    assert "see server logs" in str(exc_info.value)


def test_attach_all_connections_mysql_error_is_redacted(
    tmp_path: Path, con, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Proves embeds_credentials_in_errors scales to a new connector type
    with zero manual edits to a redaction set — MysqlConnector never had
    to be added anywhere in registry.py."""
    monkeypatch.setenv("HENOSIS_TEST_MYSQL_PW", "SUPERSECRET456")
    store.insert_project_settings(con, store.ProjectSettingsRow())
    store.insert_connection(
        con,
        store.ConnectionRow(
            "my",
            "mysql",
            {
                "host": "nonexistent-host-for-tests.invalid",
                "database": "x",
                "user": "u",
                "password": "${HENOSIS_TEST_MYSQL_PW}",
            },
        ),
    )

    with pytest.raises(ConnectorError) as exc_info:
        registry.attach_all_connections(con, tmp_path)
    assert "SUPERSECRET456" not in str(exc_info.value)
    assert "see server logs" in str(exc_info.value)


def test_attach_all_connections_vault_backend_not_implemented_raises_connector_error(
    tmp_path: Path, con
) -> None:
    store.insert_project_settings(con, store.ProjectSettingsRow(secrets_backend="vault"))
    store.insert_connection(
        con, store.ConnectionRow("db", "sqlite", {"path": "${SOME_VAR}"})
    )

    with pytest.raises(ConnectorError, match="credentials"):
        registry.attach_all_connections(con, tmp_path)
