"""Built-in `DuckDBAttachConnector` implementations, one module per source
mechanism.

To add a built-in connection type, add a module here implementing a
`DuckDBAttachConnector` subclass (interface in `connectors/attach_base.py`) and
append an instance to `BUILTIN_CONNECTORS` below. A third-party type ships in
its own package via a `henosis.attach_connectors` entry point instead.
"""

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
