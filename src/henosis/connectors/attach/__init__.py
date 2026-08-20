"""Built-in `DuckDBAttachConnector` implementations, one module per source
mechanism.

This package is the contribution surface for a built-in connection type: to
add one, drop a module here implementing a `DuckDBAttachConnector` subclass
(see `connectors/attach_base.py` for the interface) and append an instance to
`BUILTIN_CONNECTORS` below. The registry glue that turns this list into
`get_connector`/`SUPPORTED_TYPES`/`attach_connection` lives in the parent
`connectors/duckdb_ext.py` facade and needs no edit.

A *third-party* type ships in its own package via a `henosis.attach_connectors`
entry point instead — it neither lives here nor edits this list (see
`attach_base.py`)."""

from __future__ import annotations

from henosis.connectors.attach.file_glob import CsvConnector, ParquetDirectoryConnector
from henosis.connectors.attach.mysql import MysqlConnector
from henosis.connectors.attach.ogr import ArcgisConnector, WfsConnector
from henosis.connectors.attach.postgres import PostgresConnector
from henosis.connectors.attach.snowflake import (
    SnowflakeAttachedConnection,
    SnowflakeConnector,
    render_snowflake_scan_sql,
)
from henosis.connectors.attach.sqlite import SqliteConnector
from henosis.connectors.attach_base import DuckDBAttachConnector

# The built-in connectors, in registration order. Adding a built-in type =
# add its module in this package and append an instance here.
BUILTIN_CONNECTORS: tuple[DuckDBAttachConnector, ...] = (
    SqliteConnector(),
    PostgresConnector(),
    MysqlConnector(),
    SnowflakeConnector(),
    CsvConnector(),
    ParquetDirectoryConnector(),
    ArcgisConnector(),
    WfsConnector(),
)

__all__ = [
    "BUILTIN_CONNECTORS",
    "ArcgisConnector",
    "CsvConnector",
    "MysqlConnector",
    "ParquetDirectoryConnector",
    "PostgresConnector",
    "SnowflakeAttachedConnection",
    "SnowflakeConnector",
    "SqliteConnector",
    "WfsConnector",
    "render_snowflake_scan_sql",
]
