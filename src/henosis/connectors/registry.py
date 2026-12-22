"""Attaches every connection declared in the compiled ontology store into the
engine's DuckDB session, resolving credentials via `security/` first.

Reads `project_settings` (for the configured secrets backend) and `connections`
from the already-open ontology.duckdb session, never re-parsing the project's
YAML.

Also owns `test_connection`: an on-demand, throwaway-connection probe of one
declared connection, used by `/v1/connections/{name}/test` and the explorer's
Sources tab, kept separate from `attach_all_connections`'s long-lived session.
"""

from __future__ import annotations

import dataclasses
import logging
import time
from datetime import UTC, datetime
from pathlib import Path

import duckdb

from henosis.connectors import documents, duckdb_ext, rest
from henosis.connectors.duckdb_ext import AttachedConnection
from henosis.connectors.fallback_base import ConnectorContext, ViewAttachedConnection
from henosis.engine.types import ConnectionNotFound, ConnectionTestResult, ConnectorError
from henosis.ontology import store
from henosis.security.backends.base import CredentialError
from henosis.security.credentials import get_backend_for_name, resolve_connection_config
from henosis.streaming.hub import STREAM_TYPES, hub_for

logger = logging.getLogger(__name__)


def _resolve_or_raise(config: dict, backend: object, name: str) -> dict:
    """Resolve a connection's `${ENV_VAR}` templates, funnelling both the
    credential-backend error and the VaultBackend NotImplementedError stub
    through the ConnectorError catalogue rather than letting a raw error
    escape the engine."""
    try:
        return resolve_connection_config(config, backend)  # type: ignore[arg-type]
    except (CredentialError, NotImplementedError) as e:
        raise ConnectorError(f"failed to resolve credentials for connection {name!r}: {e}") from e


def attach_all_connections(
    con: duckdb.DuckDBPyConnection, project_dir: Path
) -> dict[str, AttachedConnection]:
    settings = store.get_project_settings(con)
    backend = get_backend_for_name(settings.secrets_backend)

    attached: dict[str, AttachedConnection] = {}
    for info in store.list_connections(con):
        # Document stores are read per request; streams are started by the stream hub on demand.
        if info.connection_type in documents.READER_TYPES or info.connection_type in STREAM_TYPES:
            continue
        connector = duckdb_ext.get_connector(info.connection_type)
        if connector is None:
            fallback_cls = rest.get_fallback_connector(info.connection_type)
            if fallback_cls is not None:
                resolved_config = _resolve_or_raise(info.config, backend, info.name)
                fallback = fallback_cls()
                fallback.connect(
                    ConnectorContext(
                        connection_name=info.name,
                        connection=resolved_config,
                        entity_bindings=store.list_rest_entity_bindings(con, info.name),
                    )
                )
                attached[info.name] = ViewAttachedConnection(connector=fallback)
                continue
            raise ConnectorError(
                f"connection {info.name!r} has type {info.connection_type!r}, unsupported by "
                f"the registered connector set (supported: "
                f"{sorted(duckdb_ext.SUPPORTED_TYPES | rest.FALLBACK_TYPES)})"
            )

        resolved_config = _resolve_or_raise(info.config, backend, info.name)

        try:
            attached[info.name] = connector.attach(con, info.name, resolved_config, project_dir)
        except (duckdb.Error, OSError) as e:
            if connector.embeds_credentials_in_errors:
                logger.error(
                    "failed to attach connection %r (%s): %s",
                    info.name,
                    info.connection_type,
                    e,
                )
                raise ConnectorError(
                    f"failed to attach connection {info.name!r} ({info.connection_type}); "
                    f"see server logs"
                ) from e
            raise ConnectorError(
                f"failed to attach connection {info.name!r} ({info.connection_type}): {e}"
            ) from e

    return attached


def open_writer(
    store_con: duckdb.DuckDBPyConnection, name: str, project_dir: Path
) -> duckdb.DuckDBPyConnection:
    """A fresh in-memory DuckDB with only connection `name` attached, read-write,
    for an action's write; the engine's own session may be read-only."""
    settings = store.get_project_settings(store_con)
    backend = get_backend_for_name(settings.secrets_backend)
    info = store.get_connection(store_con, name)
    if info is None:
        raise ConnectorError(f"unknown connection {name!r}")
    connector = duckdb_ext.get_connector(info.connection_type)
    if connector is None:
        raise ConnectorError(f"connection {name!r} ({info.connection_type}) cannot take writes")
    writer = duckdb.connect()
    try:
        connector.attach(writer, name, _resolve_or_raise(info.config, backend, name), project_dir)
    except (duckdb.Error, OSError) as e:
        writer.close()
        raise ConnectorError(f"failed to open connection {name!r} for writing") from e
    return writer


FRESHNESS_SCAN_LIMIT = 50_000


def file_freshness(config: dict, project_dir: Path) -> tuple[str | None, str | None]:
    """A file-based source's declared path and the newest modification time under it (UTC ISO)."""
    raw = config.get("path")
    if not isinstance(raw, str) or not raw or "${" in raw or "://" in raw:
        return None, None
    base = Path(raw) if Path(raw).is_absolute() else project_dir / raw
    try:
        if base.is_file():
            newest = base.stat().st_mtime
        elif base.is_dir():
            newest = None
            for i, f in enumerate(base.rglob("*")):
                if i >= FRESHNESS_SCAN_LIMIT:
                    break
                if f.is_file():
                    m = f.stat().st_mtime
                    newest = m if newest is None or m > newest else newest
        else:
            return raw, None
    except OSError:
        return raw, None
    if newest is None:
        return raw, None
    return raw, datetime.fromtimestamp(newest, UTC).isoformat(timespec="seconds")


def test_connection(
    con: duckdb.DuckDBPyConnection, project_dir: Path, name: str
) -> ConnectionTestResult:
    result = _test_connection(con, project_dir, name)
    info = store.get_connection(con, name)
    location, updated = file_freshness(info.config if info else {}, project_dir)
    return dataclasses.replace(result, location=location, updated_at=updated)


def _test_connection(
    con: duckdb.DuckDBPyConnection, project_dir: Path, name: str
) -> ConnectionTestResult:
    info = store.get_connection(con, name)
    if info is None:
        raise ConnectionNotFound(f"no connection named {name!r} is declared")

    if info.connection_type in STREAM_TYPES:
        start = time.monotonic()
        try:
            hub_for(project_dir).ensure(
                info.name, info.connection_type, info.config, project_dir, 24
            )
            ok, detail = True, "stream started"
        except ConnectorError as e:
            ok, detail = False, str(e)
        return ConnectionTestResult(
            name=name,
            connection_type=info.connection_type,
            ok=ok,
            message=detail,
            latency_ms=round((time.monotonic() - start) * 1000, 1),
        )

    if info.connection_type in documents.READER_TYPES:
        start = time.monotonic()
        base = Path(str(info.config.get("path", "")))
        if not base.is_absolute():
            base = project_dir / base
        ok = base.is_dir()
        return ConnectionTestResult(
            name=name,
            connection_type=info.connection_type,
            ok=ok,
            message="base directory exists" if ok else f"base directory not found: {base}",
            latency_ms=(time.monotonic() - start) * 1000,
        )

    connector = duckdb_ext.get_connector(info.connection_type)
    if connector is None:
        fallback_cls = rest.get_fallback_connector(info.connection_type)
        if fallback_cls is not None:
            return _test_fallback_connection(con, project_dir, info, fallback_cls)
        return ConnectionTestResult(
            name=name,
            connection_type=info.connection_type,
            ok=False,
            message=f"no connector registered for type {info.connection_type!r}",
            latency_ms=0.0,
        )

    settings = store.get_project_settings(con)
    backend = get_backend_for_name(settings.secrets_backend)
    start = time.monotonic()

    try:
        resolved_config = resolve_connection_config(info.config, backend)
    except (CredentialError, NotImplementedError) as e:
        return ConnectionTestResult(
            name=name,
            connection_type=info.connection_type,
            ok=False,
            message=str(e),
            latency_ms=(time.monotonic() - start) * 1000,
        )

    tmp_con = duckdb.connect(":memory:")
    try:
        connector.probe(tmp_con, f"test_{name}", resolved_config, project_dir)
        ok, message = True, "ok"
    except (duckdb.Error, OSError) as e:
        ok = False
        if connector.embeds_credentials_in_errors:
            logger.error("test_connection failed for %r (%s): %s", name, info.connection_type, e)
            message = f"failed to connect ({info.connection_type}); see server logs"
        else:
            message = str(e)
    finally:
        tmp_con.close()

    return ConnectionTestResult(
        name=name,
        connection_type=info.connection_type,
        ok=ok,
        message=message,
        latency_ms=(time.monotonic() - start) * 1000,
    )


def _test_fallback_connection(
    con: duckdb.DuckDBPyConnection,
    project_dir: Path,
    info: store.ConnectionInfo,
    fallback_cls: type,
) -> ConnectionTestResult:
    """Probe a Python-fallback connection (REST): resolve credentials, build the
    client via `connect`, then run its liveness `health_check` — the fallback
    analogue of a `DuckDBAttachConnector.probe`."""
    settings = store.get_project_settings(con)
    backend = get_backend_for_name(settings.secrets_backend)
    start = time.monotonic()
    try:
        resolved_config = _resolve_or_raise(info.config, backend, info.name)
        connector = fallback_cls()
        connector.connect(ConnectorContext(connection_name=info.name, connection=resolved_config))
        ok = bool(connector.health_check())
        message = "ok" if ok else "health check failed"
    except (ConnectorError, OSError) as e:
        ok, message = False, str(e)
    return ConnectionTestResult(
        name=info.name,
        connection_type=info.connection_type,
        ok=ok,
        message=message,
        latency_ms=(time.monotonic() - start) * 1000,
    )
