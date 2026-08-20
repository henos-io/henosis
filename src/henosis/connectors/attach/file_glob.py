"""The file-glob built-in connectors (`csv`, `parquet_directory`) — no ATTACH;
`config.path` is a base directory read directly via a DuckDB table function.
They differ only in the reader function, so they share this module."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb

from henosis.connectors.attach._common import resolve_base_path
from henosis.connectors.attach_base import (
    AttachedConnection,
    DuckDBAttachConnector,
    FileGlobAttachedConnection,
)


class CsvConnector(DuckDBAttachConnector):
    """No ATTACH — `config.path` is a base directory read directly."""

    type_name = "csv"
    probe_tier = "required"
    embeds_credentials_in_errors = False

    def attach(
        self, con: duckdb.DuckDBPyConnection, alias: str, config: dict[str, Any], project_dir: Path
    ) -> AttachedConnection:
        return FileGlobAttachedConnection(
            reader_fn="read_csv_auto", base_path=resolve_base_path(config, project_dir)
        )


class ParquetDirectoryConnector(DuckDBAttachConnector):
    type_name = "parquet_directory"
    probe_tier = "required"
    embeds_credentials_in_errors = False

    def attach(
        self, con: duckdb.DuckDBPyConnection, alias: str, config: dict[str, Any], project_dir: Path
    ) -> AttachedConnection:
        return FileGlobAttachedConnection(
            reader_fn="read_parquet", base_path=resolve_base_path(config, project_dir)
        )
