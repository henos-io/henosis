"""The pluggable ATTACH-connector interface: one `DuckDBAttachConnector`
implementation per connection `type` that DuckDB can register as a native
catalog (sqlite, postgres, mysql, snowflake, ...), plus the two
`AttachedConnection` shapes `planner.py` needs to build FROM clauses.

Registered two ways: built-ins (`connectors/duckdb_ext.py`) and, for a
type henosis doesn't ship, a third party's own package via a
`pyproject.toml` entry point:

    [project.entry-points."henosis.attach_connectors"]
    my_db = "my_package.connectors:MyDbConnector"

mirroring `HenosisConnector`'s own registration exactly — adding a type is
"write a class, register it," not an edit to `duckdb_ext.py`'s dispatch,
`ontology/probe.py`'s validation tiers, and `registry.py`'s credential
redaction set all at once (the three-places problem this module replaces).

Not every source type fits this interface: it assumes ATTACH-as-a-catalog
semantics (`alias.table` addressing), which genuinely covers relational
databases but not table-function/view-registration-shaped sources like
REST APIs — those stay on the separate Python fallback connector path,
unaffected by this module.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any, Literal

import duckdb

logger = logging.getLogger(__name__)

ATTACH_CONNECTORS_ENTRY_POINT_GROUP = "henosis.attach_connectors"


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def sql_literal(value: str) -> str:
    """A SQL string literal — single-quoted, internal quotes doubled. Used to
    inline an action's `execute` statement (and its already-substituted
    parameter literals) into a `<type>_execute(...)` pass-through call, where
    DuckDB prepared-statement params can't reach the remote server."""
    return "'" + value.replace("'", "''") + "'"


@dataclass(frozen=True)
class ScanPushdown:
    """The predicate/limit/projection a pushdown-capable connection may execute
    *in the source* instead of streaming the whole table into DuckDB and
    filtering locally. Every fragment is already rendered as native SQL with
    literals inlined — a pass-through table function (e.g. `snowflake_query()`)
    can't bind DuckDB `?` params — so it is the planner's job to render only the
    dialect-portable subset (=, range, IN, IS NULL, ILIKE, LIMIT, bare-column
    projection) and leave the rest to the DuckDB-side query.

    Ignored by connections whose extension already pushes predicates down
    (postgres/mysql) or that read local files; consumed only by the wrapping
    kind (snowflake). `select` defaults to `*` (row scan); a count/facet builder
    sets it to an aggregate so the roll-up runs server-side too."""

    select: str = "*"
    where: str = ""
    group_by: str = ""
    order_by: str = ""
    limit: int | None = None


class AttachedConnection(ABC):
    """What `planner.py` needs to build a FROM clause for one attached
    connection, and what a connection-test needs to prove it's actually
    live and queryable."""

    # True only for a connection whose `scan()` wraps the pushdown in a native
    # pass-through query (snowflake). The count/facet builders read it to decide
    # whether the roll-up itself can run server-side; the row builders don't need
    # it (a pushed scan is a transparent drop-in for the plain FROM source).
    pushes_down: bool = False

    @abstractmethod
    def from_clause(self, table: str) -> str:
        """SQL FROM-clause source for `table` (a table name, or for
        file-glob shapes, a path relative to this connection's base)."""

    def scan(self, table: str, pushdown: ScanPushdown | None = None) -> str:
        """FROM-clause source for `table`, optionally executing `pushdown` in
        the source. Default ignores `pushdown` and returns `from_clause(table)`
        — the many non-pushdown shapes (postgres/mysql push predicates natively;
        file globs are local) need no change. Overridden only by a connection
        whose extension would otherwise transfer the whole table (snowflake)."""
        return self.from_clause(table)

    def stream_scan(
        self, con: duckdb.DuckDBPyConnection, table: str, pushdown: ScanPushdown | None = None
    ) -> Iterator[str]:
        """Yield FROM-clause sources for `table` — one per bounded batch — so a
        caller (`henosis sync`) can `INSERT ... SELECT` per batch and stay
        memory-bounded on a huge scan, never materialising the whole result in
        Python. Default: a single yield of `scan(table, pushdown)` — a catalog /
        file source is streamed natively by DuckDB's own INSERT...SELECT, so one
        source suffices. The native-driver (snowflake) connection overrides this
        to fetch the source in Arrow batches, registering/unregistering each on
        `con` as it goes."""
        yield self.scan(table, pushdown)

    @abstractmethod
    def round_trip_check(self, con: duckdb.DuckDBPyConnection) -> None:
        """Raise `duckdb.Error`/`OSError` if this connection isn't
        actually live and queryable. Used by `DuckDBAttachConnector.probe`
        (compile-time validation, runtime connection testing) — never
        called at ordinary engine startup, where a failed ATTACH is
        already fail-fast."""

    def close(self) -> None:  # noqa: B027 — intentional concrete no-op default
        """Release any resources held for the engine session (e.g. a live
        native-driver session and its registered views). Default no-op: an
        ATTACH-catalog / file-glob connection owns nothing beyond the DuckDB
        connection itself, which the session closes. Called by
        `EngineSession.close()` before the DuckDB connection is closed, so an
        override may still touch it (e.g. `con.unregister`)."""


@dataclass(frozen=True)
class CatalogAttachedConnection(AttachedConnection):
    """sqlite/postgres/mysql/snowflake — anything ATTACHed as a DuckDB
    catalog, addressed as `alias.table` (two-part), which resolves against
    the catalog's *default* schema (DuckDB names it `main`).

    `schema` promotes references to a three-part `alias.schema.table`. It's
    required for a multi-schema catalog whose extension does NOT remap the
    default schema from the ATTACH `schema=` key — DuckDB's snowflake
    extension is one: without it, `alias.CUSTOMER` looks in the non-existent
    `alias.main.CUSTOMER` instead of `alias.TPCH_SF1.CUSTOMER`."""

    alias: str
    schema: str | None = None

    def from_clause(self, table: str) -> str:
        if self.schema is not None:
            return f"{self.alias}.{_quote_ident(self.schema)}.{_quote_ident(table)}"
        return f"{self.alias}.{_quote_ident(table)}"

    def round_trip_check(self, con: duckdb.DuckDBPyConnection) -> None:
        con.execute(
            "SELECT count(*) FROM duckdb_tables() WHERE database_name = ?", [self.alias]
        )


@dataclass(frozen=True)
class FileGlobAttachedConnection(AttachedConnection):
    """csv/parquet_directory — no ATTACH statement; a base path read
    directly via a DuckDB table function."""

    reader_fn: Literal["read_parquet", "read_csv_auto"]
    base_path: Path

    def from_clause(self, table: str) -> str:
        path = Path(table)
        if not path.is_absolute():
            path = self.base_path / table
        return f"{self.reader_fn}({str(path)!r})"

    def round_trip_check(self, con: duckdb.DuckDBPyConnection) -> None:
        if not self.base_path.exists():
            raise OSError(f"path does not exist: {self.base_path}")


def _http_liveness(url: str, *, timeout: float = 15.0) -> None:
    """GET `url`, raising `OSError` if it isn't reachable or answers with an
    HTTP error. `urllib`'s `URLError`/`HTTPError` are already `OSError`
    subclasses, so the raise satisfies the `(duckdb.Error, OSError)` contract
    `round_trip_check` callers (probe.py, registry.test_connection) expect —
    the network analogue of `FileGlobAttachedConnection`'s path-exists check."""
    import urllib.request

    req = urllib.request.Request(url, headers={"User-Agent": "henosis"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (fixed scheme, our URL)
        status = getattr(resp, "status", 200)
        if status >= 400:
            raise OSError(f"{url} returned HTTP {status}")


@dataclass(frozen=True)
class OgrAttachedConnection(AttachedConnection):
    """arcgis/wfs — no ATTACH catalog; each layer is read directly through
    DuckDB's `spatial` extension (GDAL OGR) as a table function, the same
    table-function shape as `FileGlobAttachedConnection`. `from_clause`
    wraps the per-layer OGR dataset string in `ST_Read(...)`; the geometry
    arrives as a `geom` column (bind `spatial.geometry` via
    `ST_AsGeoJSON(geom)`). Two driver shapes differ only in how a `table`
    (the binding's `data_source.table`) becomes an OGR dataset:

    - arcgis: the table is a layer id/name appended to the service URL as
      `ESRIJSON:<service>/<table>/query?<query>` (GDAL's ESRIJSON driver
      pages past the service's maxRecordCount for us).
    - wfs: the table is a WFS typename passed as the OGR `layer` argument
      against a single `WFS:<service>` dataset.
    """

    driver: Literal["arcgis", "wfs"]
    service_url: str
    query: str = ""  # arcgis only: the query string after `?`

    def _dataset(self, table: str) -> str:
        if self.driver == "wfs":
            return f"WFS:{self.service_url}"
        return f"ESRIJSON:{self.service_url}/{table}/query?{self.query}"

    def from_clause(self, table: str) -> str:
        dataset = self._dataset(table)
        if self.driver == "wfs":
            # `table` is the WFS typename → OGR `layer` argument.
            return f"ST_Read({dataset!r}, layer = {table!r})"
        return f"ST_Read({dataset!r})"

    def round_trip_check(self, con: duckdb.DuckDBPyConnection) -> None:
        # A layer-independent liveness probe (round_trip_check gets no table):
        # the ArcGIS service's JSON metadata, or the WFS GetCapabilities.
        if self.driver == "wfs":
            sep = "&" if "?" in self.service_url else "?"
            _http_liveness(f"{self.service_url}{sep}service=WFS&request=GetCapabilities")
        else:
            _http_liveness(f"{self.service_url}?f=json")


@dataclass(frozen=True)
class DsnKey:
    """One `config` key's place in a `key=value` ATTACH DSN string.
    `dsn_key` lets a config key rename on the way in (e.g. `database`
    config -> `dbname` DSN key, postgres's own convention)."""

    config_key: str
    dsn_key: str


def build_dsn_attach_sql(
    extension: str,
    attach_type: str,
    dsn_keys: tuple[DsnKey, ...],
    alias: str,
    config: dict[str, Any],
    *,
    install_from: str | None = None,
    attach_options: str | None = None,
    dsn_separator: str = " ",
) -> tuple[str, str]:
    """Shared helper for the common `key=value` DSN shape (postgres,
    mysql) — optional, not imposed: a connector whose extension wants a
    different ATTACH string shape (e.g. a URL) just builds its own in
    `attach()` instead of calling this. Returns `(install_load_sql,
    attach_sql)`; the caller executes both against its own connection.
    `attach_options` appends extra comma-separated ATTACH options after
    `TYPE X` (e.g. `"READ_ONLY"`, which DuckDB's snowflake extension
    requires).

    `dsn_separator` joins the `key=value` pairs: a SPACE for the libpq-style
    string postgres/mysql want, but a SEMICOLON for DuckDB's snowflake
    extension — verified against a live account, where the space form silently
    mis-parses everything after the first pair (Snowflake then errors with
    `260001: user is empty`).
    """
    source = f" FROM {install_from}" if install_from else ""
    install_sql = f"INSTALL {extension}{source}; LOAD {extension};"
    parts = [f"{k.dsn_key}={config[k.config_key]}" for k in dsn_keys if k.config_key in config]
    options = f"TYPE {attach_type}" + (f", {attach_options}" if attach_options else "")
    # IF NOT EXISTS makes re-attaching an alias already in the catalog (a second
    # engine process on the same ontology.duckdb) a no-op, not a BinderException.
    attach_sql = f"ATTACH IF NOT EXISTS {dsn_separator.join(parts)!r} AS {alias} ({options})"
    return install_sql, attach_sql


class DuckDBAttachConnector(ABC):
    """One implementation per connection `type`. See module docstring for
    registration.
    """

    type_name: str
    probe_tier: Literal["required", "best_effort"] = "best_effort"
    # Whether a failed attach's duckdb.Error can echo a resolved secret
    # back verbatim (true for any DSN-embedding network connector; false
    # for path-only sources like sqlite/csv/parquet_directory, whose
    # errors are just file paths).
    embeds_credentials_in_errors: bool = True

    @abstractmethod
    def attach(
        self,
        con: duckdb.DuckDBPyConnection,
        alias: str,
        config: dict[str, Any],
        project_dir: Path,
    ) -> AttachedConnection:
        """Run whatever INSTALL/LOAD/ATTACH this type needs (or, for a
        file-glob type, just resolve the base path — no ATTACH at all).
        Raise `duckdb.Error`/`OSError` on failure."""

    # Whether this connection type can run a routed write action
    # (engine.perform_action). False for read-only/file-glob/OGR types, which
    # raise a clear error rather than silently doing nothing.
    supports_actions: bool = False

    def build_execute_sql(self, alias: str, statement: str) -> str:
        """The DuckDB SQL that runs `statement` (a `CALL ...` or write SQL,
        already parameter-substituted) against this attached connection — the
        action-dispatch counterpart to `AttachedConnection.from_clause`.
        Default raises: a type must opt in by overriding (see
        `supports_actions`). Postgres/mysql wrap it in the extension's
        `<type>_execute` remote pass-through; sqlite runs it directly."""
        raise NotImplementedError(
            f"connection type {self.type_name!r} does not support actions"
        )

    def probe(
        self,
        con: duckdb.DuckDBPyConnection,
        alias: str,
        config: dict[str, Any],
        project_dir: Path,
    ) -> None:
        """Default: attach() then round_trip_check(). One implementation
        used identically by `ontology/probe.py` (compile-time) and
        `connectors/registry.py`'s `test_connection` (runtime) — override
        only if a type's default check doesn't fit."""
        self.attach(con, alias, config, project_dir).round_trip_check(con)


def _discovered_connectors() -> dict[str, DuckDBAttachConnector]:
    discovered: dict[str, DuckDBAttachConnector] = {}
    for ep in entry_points(group=ATTACH_CONNECTORS_ENTRY_POINT_GROUP):
        connector_cls = ep.load()
        discovered[ep.name] = connector_cls()
    return discovered


def build_registry(builtin: dict[str, DuckDBAttachConnector]) -> dict[str, DuckDBAttachConnector]:
    """Merges `builtin` with entry-point-discovered connectors —
    entry-point registrations win on a name collision (with a logged
    warning), the same precedence a plugin system conventionally gives an
    explicit third-party registration over a built-in default."""
    registry = dict(builtin)
    for name, connector in _discovered_connectors().items():
        if name in registry:
            logger.warning(
                "attach connector %r registered via entry point overrides the built-in "
                "implementation",
                name,
            )
        registry[name] = connector
    return registry
