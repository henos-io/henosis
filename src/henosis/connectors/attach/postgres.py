"""The `postgres` built-in connector — a `key=value` DSN ATTACH via the
DuckDB postgres extension."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb

from henosis.connectors.attach_base import (
    AttachedConnection,
    CatalogAttachedConnection,
    DsnKey,
    DuckDBAttachConnector,
    build_dsn_attach_sql,
    sql_literal,
)


class PostgresConnector(DuckDBAttachConnector):
    type_name = "postgres"
    probe_tier = "best_effort"
    supports_actions = True

    _DSN_KEYS = (
        DsnKey("host", "host"),
        DsnKey("database", "dbname"),
        DsnKey("user", "user"),
        DsnKey("password", "password"),
        DsnKey("port", "port"),
    )

    def build_execute_sql(self, alias: str, statement: str) -> str:
        # `postgres_execute` runs a no-result statement (incl. `CALL proc(...)`)
        # on the remote server — the `execute` half of postgres_query/execute.
        return f"CALL postgres_execute({sql_literal(alias)}, {sql_literal(statement)})"

    def attach(
        self, con: duckdb.DuckDBPyConnection, alias: str, config: dict[str, Any], project_dir: Path
    ) -> AttachedConnection:
        install_sql, attach_sql = build_dsn_attach_sql(
            "postgres", "POSTGRES", self._DSN_KEYS, alias, config
        )
        con.execute(install_sql)
        con.execute(attach_sql)
        return CatalogAttachedConnection(alias=alias)
