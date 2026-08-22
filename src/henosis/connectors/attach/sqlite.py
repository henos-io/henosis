"""The `sqlite` built-in connector — a path-based DuckDB ATTACH."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb

from henosis.connectors.attach._common import resolve_base_path
from henosis.connectors.attach_base import (
    AttachedConnection,
    CatalogAttachedConnection,
    DuckDBAttachConnector,
)


class SqliteConnector(DuckDBAttachConnector):
    """Path-based ATTACH — not a `key=value` DSN, so it doesn't go
    through `build_dsn_attach_sql`."""

    type_name = "sqlite"
    probe_tier = "required"
    embeds_credentials_in_errors = False
    supports_actions = True

    def build_execute_sql(self, alias: str, statement: str) -> str:
        return statement

    def attach(
        self, con: duckdb.DuckDBPyConnection, alias: str, config: dict[str, Any], project_dir: Path
    ) -> AttachedConnection:
        con.execute("INSTALL sqlite; LOAD sqlite;")
        path = resolve_base_path(config, project_dir)
        con.execute(f"ATTACH IF NOT EXISTS {str(path)!r} AS {alias} (TYPE sqlite)")
        return CatalogAttachedConnection(alias=alias)
