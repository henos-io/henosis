"""The `snowflake` built-in connector — a first-party native-driver source,
NOT a DuckDB ATTACH or community extension.

`SnowflakeConnector.attach` opens a snowflake-connector-python session; the
returned `SnowflakeAttachedConnection` fetches pushed native SQL as Arrow and
registers it as session-scoped local DuckDB relations (`con.register`), the
same fetch-and-register shape as the REST fallback. There is deliberately no
ATTACH and no extension in the query path — the community extension's
`snowflake_query()` pass-through SEGFAULTS under an outer projection (verified
against a live account)."""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import duckdb

from henosis.connectors.attach_base import (
    AttachedConnection,
    DuckDBAttachConnector,
    ScanPushdown,
    _quote_ident,
)
from henosis.engine.types import ConnectorError

# Cap on how many pushed-scan views the connection keeps registered at once;
# older views are unregistered as new ones arrive. One engine op registers at
# most two live pushed views of the same table (list_entities builds its rows
# query and its count query before either executes).
_PUSHED_VIEW_CAP = 16

# Target rows per coalesced streaming chunk (SnowflakeAttachedConnection.stream_scan):
# big enough to amortise DuckDB's per-INSERT overhead, small enough that one chunk
# stays a light, bounded resident set (~1M 2-int rows ≈ a few MB of Arrow).
_STREAM_CHUNK_ROWS = 1_000_000


def _safe_view_suffix(source_key: str) -> str:
    """A source table name reduced to a bare SQL identifier fragment, so the
    registered view name the planner splices unquoted into a FROM clause is
    always valid (mirrors fallback_base.ViewAttachedConnection.register)."""
    return re.sub(r"\W+", "_", source_key).strip("_") or "table"


def render_snowflake_scan_sql(
    schema: str | None, table: str, pushdown: ScanPushdown | None
) -> str:
    """The native Snowflake SQL for a (schema-qualified) table read, optionally
    pushing a ScanPushdown's predicate/roll-up/limit into the warehouse. Every
    fragment is already native SQL with literals inlined (planner._native_*), so
    this just assembles them — the SnowflakeConnector runs the result directly
    through snowflake-connector-python, never through DuckDB, so there is no
    param binding and no extension in the query path.

    `pushdown=None` (relationship / derived / history / bulk-sync builders that
    call `from_clause`) is a whole-table `SELECT *`; a pushed row scan keeps
    `select='*'` too (only the predicate/limit push — projection pushdown is a
    later optimisation), while count/facet builders set `select` to the
    server-side aggregate."""
    native_table = _quote_ident(table) if schema is None else (
        f"{_quote_ident(schema)}.{_quote_ident(table)}"
    )
    if pushdown is None:
        return f"SELECT * FROM {native_table}"
    parts = [f"SELECT {pushdown.select} FROM {native_table}"]
    if pushdown.where:
        parts.append(f"WHERE {pushdown.where}")
    if pushdown.group_by:
        parts.append(f"GROUP BY {pushdown.group_by}")
    if pushdown.order_by:
        parts.append(f"ORDER BY {pushdown.order_by}")
    if pushdown.limit is not None:
        parts.append(f"LIMIT {pushdown.limit}")
    return " ".join(parts)


class SnowflakeAttachedConnection(AttachedConnection):
    """A first-party Snowflake source: rows are fetched over a live
    snowflake-connector-python session and registered as session-scoped DuckDB
    relations (`con.register`), the same fetch-and-register shape as the REST
    fallback (fallback_base.ViewAttachedConnection). There is deliberately NO
    DuckDB ATTACH and NO community extension in the query path — the extension's
    `snowflake_query()` pass-through SEGFAULTS when DuckDB wraps it in an outer
    projection (verified against a live account), so instead the native SQL runs
    in Snowflake proper, arrives as Arrow, and the planner's outer SELECT reads
    the LOCAL registered relation.

    `scan()` (the primary read methods: get_entity/list/count/search/facet/
    observations) pushes the predicate/limit/roll-up into Snowflake — the
    dominant transfer win. `from_clause()` (relationship / derived / history /
    bulk-edge-sync builders) materialises the WHOLE table, cached per table;
    those paths are unpushed for now (a full-table transfer, same order as the
    old extension catalog managed) and are the next optimisation target."""

    pushes_down = True

    def __init__(
        self,
        con: duckdb.DuckDBPyConnection,
        sf: Any,
        schema: str | None = None,
    ) -> None:
        self._con = con
        self._sf = sf  # a live snowflake-connector-python connection
        self.schema = schema
        self._counter = 0
        # Whole-table reads are reused across a session — relationships, history
        # and sync scan the same table repeatedly.
        self._full_table_views: dict[str, str] = {}
        # Pushed reads get a fresh view each call — content differs per query and
        # a build can hold two of the same table live at once.
        self._pushed_views: list[str] = []

    def _materialize(self, native_sql: str, source_key: str) -> str:
        """Run `native_sql` in Snowflake, register the Arrow result as a fresh
        session view, and return its name. Any driver failure becomes a
        ConnectorError — this executes at planner build time, before
        engine._execute's own duckdb.Error→ConnectorError wrap, so it must map
        into the same catalogue itself."""
        cur = self._sf.cursor()
        try:
            cur.execute(native_sql)
            # force_return_table=True yields an empty-but-schema'd table for a
            # zero-row result, so the outer SELECT's column references resolve.
            table = cur.fetch_arrow_all(force_return_table=True)
        except Exception as e:  # noqa: BLE001 — any driver/network error → catalogue
            raise ConnectorError(f"Snowflake query failed: {e}", cause=e) from e
        finally:
            cur.close()
        self._counter += 1
        view = f"sf_view_{self._counter}_{_safe_view_suffix(source_key)}"
        self._con.register(view, table)
        return view

    def from_clause(self, table: str) -> str:
        view = self._full_table_views.get(table)
        if view is None:
            view = self._materialize(render_snowflake_scan_sql(self.schema, table, None), table)
            self._full_table_views[table] = view
        return view

    def scan(self, table: str, pushdown: ScanPushdown | None = None) -> str:
        if pushdown is None:
            return self.from_clause(table)
        view = self._materialize(
            render_snowflake_scan_sql(self.schema, table, pushdown), table
        )
        self._pushed_views.append(view)
        while len(self._pushed_views) > _PUSHED_VIEW_CAP:
            self._unregister(self._pushed_views.pop(0))
        return view

    def stream_scan(
        self, con: duckdb.DuckDBPyConnection, table: str, pushdown: ScanPushdown | None = None
    ) -> Iterator[str]:
        """Fetch the pushed scan from Snowflake in Arrow batches (never the whole
        result at once), coalescing them into ~`_STREAM_CHUNK_ROWS`-row chunks and
        yielding each as a registered session view — so `henosis sync` inserts a
        bounded chunk at a time and stays memory-safe on a billion-row fact table.
        Coalescing keeps the resident set to one chunk while cutting the number of
        DuckDB register/insert cycles ~100× vs. one-per-driver-batch (the driver's
        own batches are small, and per-statement overhead — not the network — is
        what makes naive per-batch streaming slow). Each view is unregistered as
        soon as its chunk is consumed."""
        import pyarrow as pa

        native_sql = render_snowflake_scan_sql(self.schema, table, pushdown)
        cur = self._sf.cursor()
        try:
            cur.execute(native_sql)
            batches = cur.fetch_arrow_batches() or []
        except Exception as e:  # noqa: BLE001 — any driver/network error → catalogue
            cur.close()
            raise ConnectorError(f"Snowflake stream query failed: {e}", cause=e) from e
        self._counter += 1
        tag = f"sf_stream_{self._counter}_{_safe_view_suffix(table)}"
        buf: list[Any] = []
        buf_rows = 0
        idx = 0

        def _emit_chunk(chunk_index: int) -> str:
            combined = pa.concat_tables(buf) if len(buf) > 1 else buf[0]
            view = f"{tag}_{chunk_index}"
            con.register(view, combined)
            return view

        try:
            for batch in batches:
                buf.append(batch)
                buf_rows += batch.num_rows
                if buf_rows >= _STREAM_CHUNK_ROWS:
                    view = _emit_chunk(idx)
                    try:
                        yield view
                    finally:
                        self._unregister(view)
                    buf, buf_rows, idx = [], 0, idx + 1
            if buf:
                view = _emit_chunk(idx)
                try:
                    yield view
                finally:
                    self._unregister(view)
        finally:
            cur.close()

    def _unregister(self, view: str) -> None:
        try:
            self._con.unregister(view)
        except (duckdb.Error, KeyError):
            pass  # already gone / con closing — nothing to reclaim

    def round_trip_check(self, con: duckdb.DuckDBPyConnection) -> None:
        try:
            cur = self._sf.cursor()
            try:
                cur.execute("SELECT 1")
            finally:
                cur.close()
        except Exception as e:  # noqa: BLE001 — probe callers expect duckdb.Error/OSError
            raise OSError(f"Snowflake round-trip check failed: {e}") from e

    def close(self) -> None:
        for view in (*self._pushed_views, *self._full_table_views.values()):
            self._unregister(view)
        self._pushed_views.clear()
        self._full_table_views.clear()
        try:
            self._sf.close()
        except Exception:  # noqa: BLE001 — best-effort teardown
            pass


class SnowflakeConnector(DuckDBAttachConnector):
    """A first-party, native-driver Snowflake connector — NOT a DuckDB ATTACH.
    `attach()` opens a snowflake-connector-python session; the returned
    SnowflakeAttachedConnection fetches pushed native SQL as Arrow and registers
    it locally (see that class). snowflake-connector-python is an OPTIONAL
    dependency (Principle VI, lean core) — `pip install henosis-engine[snowflake]` — so
    attach lazy-imports it and raises a clear OSError if it is absent.

    Connection failures (missing package, bad credentials, unreachable account)
    are raised as OSError so both the attach loop and `test_connection`'s probe
    (which catch duckdb.Error/OSError) funnel them through the ConnectorError
    catalogue with credential redaction. CI has no live account, so coverage is
    scoped to the native-SQL rendering, the fetch-and-register round trip
    (against a fake session), and the missing-dep/unreachable error path.
    """

    type_name = "snowflake"
    probe_tier = "best_effort"

    # The snowflake-connector-python connect() kwargs henosis surfaces as
    # connection config keys — its own field names, so no DSN renaming.
    _CONNECT_KEYS = ("account", "user", "password", "warehouse", "database", "schema", "role")
    # Config keys still meaningful under the SPCS ambient session, where auth is
    # the service OAuth token rather than user/password (account/host come from
    # the platform-injected env vars).
    _SPCS_PASSTHROUGH_KEYS = ("warehouse", "database", "schema", "role")
    # Where Snowpark Container Services mounts the service login token. Refreshed
    # every few minutes, so it is read at connect time and never cached.
    _SPCS_TOKEN_PATH = "/snowflake/session/token"

    def attach(
        self, con: duckdb.DuckDBPyConnection, alias: str, config: dict[str, Any], project_dir: Path
    ) -> AttachedConnection:
        try:
            import snowflake.connector as sf_connector
        except ImportError as e:
            raise OSError(
                "the 'snowflake' connection type requires snowflake-connector-python; "
                "install it with `pip install henosis-engine[snowflake]`"
            ) from e
        if config.get("use_spcs_session"):
            connect_kwargs = self._spcs_connect_kwargs(config)
        else:
            connect_kwargs = {k: config[k] for k in self._CONNECT_KEYS if k in config}
        try:
            sf = sf_connector.connect(**connect_kwargs)
        except OSError:
            raise  # _spcs_connect_kwargs already funnels its own failures here
        except Exception as e:  # noqa: BLE001 — snowflake errors → OSError contract
            raise OSError(
                f"failed to connect to Snowflake account {config.get('account')!r}: {e}"
            ) from e
        return SnowflakeAttachedConnection(con=con, sf=sf, schema=config.get("schema"))

    @classmethod
    def _spcs_connect_kwargs(cls, config: dict[str, Any]) -> dict[str, Any]:
        """Build connect() kwargs for the Snowpark Container Services ambient
        session: the OAuth login token Snowflake mounts inside the container, with
        host/account from the platform-injected SNOWFLAKE_HOST / SNOWFLAKE_ACCOUNT
        env vars (both explicitly overridable via config for local testing). No
        credential ever crosses the SecretsBackend for an in-account source — the
        app queries the consumer's own warehouse under its granted application
        role. OSError is the connector's connection-failure contract (see
        `attach`), so every not-in-SPCS / misconfigured case raises it directly."""
        token_path = config.get("token_path", cls._SPCS_TOKEN_PATH)
        try:
            token = Path(token_path).read_text().strip()
        except OSError as e:
            raise OSError(
                f"Snowpark session token not readable at {token_path!r}; "
                "'use_spcs_session' only works inside a Snowpark Container Services container"
            ) from e
        host = config.get("host") or os.environ.get("SNOWFLAKE_HOST")
        account = config.get("account") or os.environ.get("SNOWFLAKE_ACCOUNT")
        if not host or not account:
            raise OSError(
                "'use_spcs_session' requires SNOWFLAKE_HOST and SNOWFLAKE_ACCOUNT "
                "(injected by Snowpark Container Services) or explicit host/account in config"
            )
        kwargs: dict[str, Any] = {
            "authenticator": "oauth",
            "token": token,
            "host": host,
            "account": account,
        }
        kwargs.update({k: config[k] for k in cls._SPCS_PASSTHROUGH_KEYS if k in config})
        return kwargs
