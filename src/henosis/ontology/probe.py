"""Compile-time DuckDB probe for `expr:` transforms and `derived_from.expr`.

Each referenced `connection` is attached and the expression probed against the
bound table, using a short-lived in-memory connection and the same
`DuckDBAttachConnector` registry the engine uses at runtime. `${ENV_VAR}`
credential templates resolve via `security/` at ATTACH time.

Severity follows the connector's registered `probe_tier`:

- `required` (sqlite, csv, parquet_directory, file — all DuckDB core, no
  network `INSTALL`): attach failures are errors.
- `best_effort` (postgres, mysql, snowflake): attach failures are warnings,
  since a network `INSTALL` can legitimately fail offline.
- No registered connector (bigquery, mongodb, mssql, rest, pi_web_api, ...):
  skipped with an informational note.

`derived_from.expr` cannot be probed against the bound table — its identifiers
are `inputs` names the engine computes at query time, which exist on no table.
It gets a syntax-only check against a synthetic single-row table typed from the
declared input names.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import duckdb

from henosis.connectors import duckdb_ext
from henosis.connectors.attach_base import AttachedConnection
from henosis.ontology.compiler import _serialize_column_mapping, connection_config
from henosis.ontology.models import (
    Connection,
    EntityDataSource,
    EntityType,
    ExprColumn,
    Project,
)
from henosis.ontology.validator import ValidationIssue
from henosis.security.backends.base import CredentialError, SecretsBackend
from henosis.security.credentials import get_backend, resolve_connection_config


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _probe_from_clause(attached: AttachedConnection, table: str) -> str:
    """`_probe_one_expr` may be given a bare `SELECT ...` subquery instead
    of a table name (an `expr:` column can bind against a query, not just
    a table) — `AttachedConnection.from_clause` only knows about real
    table/path names, so that one extra wrapping stays probe-local."""
    is_query = table.strip().upper().startswith("SELECT")
    return f"({table})" if is_query else attached.from_clause(table)


def _ensure_attached(
    con: duckdb.DuckDBPyConnection,
    conn_name: str,
    conn_def: Connection,
    project_dir: Path,
    attached: dict[str, AttachedConnection | None],
    issues: list[ValidationIssue],
    backend: SecretsBackend,
) -> AttachedConnection | None:
    if conn_name in attached:
        return attached[conn_name]

    ctype = conn_def.type.value
    alias = f"probe_{conn_name}"
    connector = duckdb_ext.get_connector(ctype)

    if connector is None:
        issues.append(
            ValidationIssue(
                path=f"connections/{conn_name}",
                severity="info",
                message=f"expr probing skipped: connection type {ctype!r} has no registered "
                f"attach connector",
                expected="a connection type with a registered DuckDBAttachConnector "
                "(built-in or via the henosis.attach_connectors entry point)",
                spec_ref="https://henos.io/docs/ontology-and-data-sources#compile-and-serve",
            )
        )
        attached[conn_name] = None
        return None

    try:
        resolved_config = resolve_connection_config(connection_config(conn_def), backend)
        result = connector.attach(con, alias, resolved_config, project_dir)
        attached[conn_name] = result
        return result
    except (duckdb.Error, OSError, CredentialError) as e:
        severity: Literal["error", "warning"] = (
            "error" if connector.probe_tier == "required" else "warning"
        )
        issues.append(
            ValidationIssue(
                path=f"connections/{conn_name}",
                severity=severity,
                message=f"could not attach connection {conn_name!r} ({ctype}) for expr "
                f"probing: {e}",
                expected="a reachable connection, or accept exprs against this connection go "
                "unvalidated",
                spec_ref="https://henos.io/docs/ontology-and-data-sources#compile-and-serve",
            )
        )
        attached[conn_name] = None
        return None


def _probe_one_expr(
    con: duckdb.DuckDBPyConnection,
    attached: AttachedConnection,
    table: str,
    expr: str,
    entity_type_name: str,
    section: str,
    field_path: str,
) -> list[ValidationIssue]:
    sql = f"SELECT {expr} FROM {_probe_from_clause(attached, table)} LIMIT 0"
    try:
        con.execute(sql)
        return []
    except duckdb.Error as e:
        return [
            ValidationIssue(
                path=f"EntityType[{entity_type_name}]/data_source"
                f"{'' if section == 'primary' else '/' + section}/columns/{field_path}/expr",
                message=f"expr failed to validate against {table!r}: {e}",
                expected="a valid DuckDB scalar SQL expression referencing columns that exist "
                "on the bound table",
                spec_ref="https://henos.io/docs/ontology-and-data-sources#compile-and-serve",
            )
        ]


def _probe_derived_expr(
    con: duckdb.DuckDBPyConnection,
    entity_type_name: str,
    prop_name: str,
    input_names: list[str],
    expr: str,
) -> list[ValidationIssue]:
    """Syntax-only check: derived_from.expr's identifiers are `inputs`
    names, not real source columns, so there is no bound table to probe
    against. This validates SQL syntax and identifier references against a
    synthetic single-row table typed from the declared input names — weaker
    than `_probe_one_expr`.
    """
    if not input_names:
        return []
    select_cols = ", ".join(f"NULL::DOUBLE AS {_quote_ident(n)}" for n in input_names)
    sql = f"SELECT {expr} FROM (SELECT {select_cols}) LIMIT 0"
    try:
        con.execute(sql)
        return []
    except duckdb.Error as e:
        return [
            ValidationIssue(
                path=f"EntityType[{entity_type_name}]/state/{prop_name}/derived_from/expr",
                message=f"derived_from.expr failed a syntax-only check against synthetic input "
                f"names {input_names}: {e}",
                expected="a valid DuckDB scalar SQL expression referencing only the declared "
                "`inputs` names (syntax-only check — not validated against real aggregate "
                "values; see https://henos.io/docs/ontology-and-data-sources#compile-and-serve)",
                spec_ref="https://henos.io/docs/ontology-and-data-sources#compile-and-serve",
            )
        ]


def _probe_rest_source(
    ds: EntityDataSource,
    conn_def: Connection,
    project_dir: Path,
    entity_type_name: str,
    backend: SecretsBackend,
) -> list[ValidationIssue]:
    """Reachability + mapped-field-presence probe for a REST source binding.
    Network/credential failures are warnings (best-effort tier, matching the
    network connectors above); a reachable endpoint whose sample rows are
    missing a declared mapped field is a hard error — a real config bug, not
    environmental flakiness."""
    from henosis.connectors import rest as rest_connector
    from henosis.connectors.fallback_base import ConnectorContext
    from henosis.engine.types import ConnectorError

    assert ds.rest is not None
    path = f"EntityType[{entity_type_name}]/data_source/rest"
    column_mapping = _serialize_column_mapping(ds.columns)
    try:
        resolved = resolve_connection_config(connection_config(conn_def), backend)
        connector = rest_connector.RestConnector()
        connector.connect(
            ConnectorContext(
                connection_name=ds.connection,
                connection=resolved,
                entity_bindings=[
                    {
                        "entity_type": entity_type_name,
                        "source_table": ds.rest["collection"],
                        "id_column": ds.id_column,
                        "id_prefix": ds.id_prefix,
                        "column_mapping": column_mapping,
                        "rest": ds.rest,
                    }
                ],
            )
        )
    except (CredentialError, ConnectorError) as e:
        return [
            ValidationIssue(
                path=path,
                severity="warning",
                message=f"rest source probe skipped — could not configure connection "
                f"{ds.connection!r}: {e}",
                expected="a resolvable rest connection, or accept the binding goes unvalidated "
                "until query time",
                spec_ref="https://henos.io/docs/ontology-and-data-sources#two-more-binding-options",
            )
        ]

    try:
        sample = connector.sample(entity_type_name, max_pages=1)
    except (ConnectorError, OSError) as e:
        return [
            ValidationIssue(
                path=path,
                severity="warning",
                message=f"rest source probe could not reach {ds.rest['collection']!r} on "
                f"connection {ds.connection!r}: {e}",
                expected="a reachable collection endpoint returning a JSON row array",
                spec_ref="https://henos.io/docs/ontology-and-data-sources#two-more-binding-options",
            )
        ]

    if not sample:
        return [
            ValidationIssue(
                path=path,
                severity="info",
                message=f"rest source {ds.rest['collection']!r} returned no rows — mapped-field "
                f"presence could not be verified at compile time",
                expected="a non-empty sample to validate the field map against",
                spec_ref="https://henos.io/docs/ontology-and-data-sources#two-more-binding-options",
            )
        ]

    observed = {k for rec in sample for k in rec}
    expected = rest_connector.RestConnector._expected_columns(ds.id_column, column_mapping)
    missing = [c for c in expected if c not in observed]
    if missing:
        return [
            ValidationIssue(
                path=path,
                severity="error",
                message=f"rest source {ds.rest['collection']!r} sample is missing mapped "
                f"field(s) {missing} (response fields: {sorted(observed)})",
                expected="every mapped response field (and id_column) present in the API response",
                spec_ref="https://henos.io/docs/ontology-and-data-sources#two-more-binding-options",
            )
        ]
    return []


def probe_expressions(
    project: Project, entity_types: dict[str, EntityType], project_dir: Path
) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    con = duckdb.connect(":memory:")
    attached: dict[str, AttachedConnection | None] = {}
    backend = get_backend(project)

    try:
        for et in entity_types.values():
            for section, ds in et.iter_data_sources():
                conn_def = project.connections.get(ds.connection)
                if conn_def is None:
                    continue
                if isinstance(ds, EntityDataSource) and ds.rest is not None:
                    issues += _probe_rest_source(ds, conn_def, project_dir, et.name, backend)
                    continue
                attached_conn = _ensure_attached(
                    con, ds.connection, conn_def, project_dir, attached, issues, backend
                )
                if attached_conn is None or ds.table is None:
                    continue
                for field_path, mapping in ds.columns.items():
                    if isinstance(mapping, ExprColumn):
                        issues += _probe_one_expr(
                            con, attached_conn, ds.table, mapping.expr, et.name, section, field_path
                        )

            for prop_name, sp in et.state.items():
                if sp.derived_from is not None:
                    issues += _probe_derived_expr(
                        con, et.name, prop_name, list(sp.derived_from.inputs), sp.derived_from.expr
                    )
    finally:
        con.close()

    return issues
