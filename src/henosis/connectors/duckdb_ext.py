"""ATTACH-connector dispatch for the engine's long-lived query session — the
facade over the built-in connectors in `connectors/attach/`.

Merges the built-in list with entry-point-discovered third-party connectors
(`build_registry`) and exposes the lookup and dispatch surface
(`get_connector`, `SUPPORTED_TYPES`, `attach_connection`) used by the engine,
planner and probe.

`config` values passed to `attach()` must already have credentials resolved —
that is `registry.py`'s job; this module never touches `${VAR}` templates. The
Snowflake read-path symbols are re-exported for callers that import them here.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb

from henosis.connectors.attach import (
    BUILTIN_CONNECTORS,
    SnowflakeAttachedConnection,
    render_snowflake_scan_sql,
)
from henosis.connectors.attach_base import (
    AttachedConnection,
    CatalogAttachedConnection,
    DuckDBAttachConnector,
    FileGlobAttachedConnection,
    OgrAttachedConnection,
    build_registry,
)

__all__ = [
    "AttachedConnection",
    "CatalogAttachedConnection",
    "FileGlobAttachedConnection",
    "OgrAttachedConnection",
    "SnowflakeAttachedConnection",
    "render_snowflake_scan_sql",
    "attach_connection",
    "attach_sqlite",
    "get_connector",
    "SUPPORTED_TYPES",
]


_BUILTIN: dict[str, DuckDBAttachConnector] = {c.type_name: c for c in BUILTIN_CONNECTORS}

_REGISTRY: dict[str, DuckDBAttachConnector] = build_registry(_BUILTIN)

SUPPORTED_TYPES = frozenset(_REGISTRY)


def get_connector(connection_type: str) -> DuckDBAttachConnector | None:
    return _REGISTRY.get(connection_type)


def attach_sqlite(
    con: duckdb.DuckDBPyConnection, alias: str, config: dict[str, Any], project_dir: Path
) -> AttachedConnection:
    """Kept as a direct entry point (used by tests and by any caller that
    already knows the type is sqlite) — delegates to the registered
    connector like everything else."""
    return _BUILTIN["sqlite"].attach(con, alias, config, project_dir)


def attach_connection(
    con: duckdb.DuckDBPyConnection,
    name: str,
    connection_type: str,
    config: dict[str, Any],
    project_dir: Path,
) -> AttachedConnection:
    """Dispatches to the registered connector for `connection_type`.
    Caller (registry.py) is responsible for checking `connection_type`
    against `SUPPORTED_TYPES` first.
    """
    connector = get_connector(connection_type)
    if connector is None:
        raise KeyError(connection_type)
    return connector.attach(con, name, config, project_dir)
