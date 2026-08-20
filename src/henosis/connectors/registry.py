"""Attaches every connection declared in the compiled ontology store into
the engine's DuckDB session, resolving credentials via security/ first.

Reads `project_settings` (for the configured secrets backend) and
`connections` from the already-open ontology.duckdb session — never
re-parses the project's YAML.

Also owns `test_connection`: an on-demand, throwaway-connection probe of
one declared connection (REST `/v1/connections/{name}/test`, the explorer
Sources tab) — deliberately separate from `attach_all_connections`'s
long-lived engine session, so a bad test can never corrupt or block it.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path

import duckdb

from henosis.connectors import documents, duckdb_ext, rest
from henosis.connectors.duckdb_ext import AttachedConnection
from henosis.connectors.fallback_base import ConnectorContext, ViewAttachedConnection
from henosis.engine.types import ConnectionNotFound, ConnectionTestResult, ConnectorError
from henosis.ontology import store
from henosis.security.backends.base import CredentialError
from henosis.security.credentials import get_backend_for_name, resolve_connection_config

logger = logging.getLogger(__name__)


def _resolve_or_raise(config: dict, backend: object, name: str) -> dict:
    """Resolve a connection's `${ENV_VAR}` templates, funnelling both the
    credential-backend error and the VaultBackend NotImplementedError stub
    through the ConnectorError catalogue rather than letting a raw error
    escape the engine."""
    try:
        return resolve_connection_config(config, backend)  # type: ignore[arg-type]
    except (CredentialError, NotImplementedError) as e:
        raise ConnectorError(
            f"failed to resolve credentials for connection {name!r}: {e}"
        ) from e


def attach_all_connections(
    con: duckdb.DuckDBPyConnection, project_dir: Path
) -> dict[str, AttachedConnection]:
    settings = store.get_project_settings(con)
    backend = get_backend_for_name(settings.secrets_backend)

    attached: dict[str, AttachedConnection] = {}
    for info in store.list_connections(con):
        # Byte-store connections (documents.READER_TYPES, e.g. `file`) hold
        # document content, not queryable rows — nothing to ATTACH; they're
        # consumed by engine.get_document via connectors/documents.py.
        if info.connection_type in documents.READER_TYPES:
            continue
        connector = duckdb_ext.get_connector(info.connection_type)
        if connector is None:
            # Not an ATTACH-catalog type — try the Python-fallback (fetch +
            # view-registration) path (REST today). Its rows materialise lazily
            # at query time, so attach only builds the authenticated client.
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
            # OSError is the native-driver connection-failure contract (e.g.
            # Snowflake: missing snowflake-connector-python, bad credentials, or
            # an unreachable account), the same shape round_trip_check raises.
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


def test_connection(
    con: duckdb.DuckDBPyConnection, project_dir: Path, name: str
) -> ConnectionTestResult:
    info = store.get_connection(con, name)
    if info is None:
        raise ConnectionNotFound(f"no connection named {name!r} is declared")

    # Byte-store connections (document readers) have no DuckDB connector to
    # probe — their health is simply whether the base directory resolves.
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
