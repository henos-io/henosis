"""The built-in `rest` fallback connector.

A REST API is view-registration-shaped, not ATTACH-shaped (attach_base.py's
module docstring), so it rides the Python-fallback path: this connector
*fetches* JSON rows and registers them as a session-scoped in-memory DuckDB
view at query time (`ViewAttachedConnection`), never writing to
ontology.duckdb (federation).

HTTP is dlt's `RESTClient` (`dlt.sources.helpers.rest_client`) used
CLIENT-ONLY — its paginators + auth strategies, never its pipeline/destination
(which persist). This client-only boundary is enforced by
tests/unit/test_dlt_import_boundary.py.

The `_build_auth` builder here turns a resolved connection config's `auth`
block into a dlt auth object; it is deliberately shared by the source fetch
and the REST action dispatch so both halves authenticate one way.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pyarrow as pa
import requests
from dlt.sources.helpers.rest_client import RESTClient
from dlt.sources.helpers.rest_client.auth import (
    APIKeyAuth,
    AuthConfigBase,
    BearerTokenAuth,
    HttpBasicAuth,
)
from dlt.sources.helpers.rest_client.paginators import (
    BasePaginator,
    HeaderLinkPaginator,
    JSONResponseCursorPaginator,
    OffsetPaginator,
    PageNumberPaginator,
)

from henosis.connectors.fallback_base import (
    ConnectorContext,
    FetchRequest,
    HenosisConnector,
    build_fallback_registry,
)
from henosis.connectors.pi_web_api import PiWebApiConnector
from henosis.engine.types import ConnectorError

_DEFAULT_TIMEOUT_SECONDS = 15
_DEFAULT_PAGE_SIZE = 100


def _select_root(payload: Any, root: str | None) -> Any:
    """Descend a (possibly dotted) `root` key into a JSON payload to reach the
    row array/object. `root=None` returns the payload unchanged."""
    if not root:
        return payload
    node = payload
    for key in root.split("."):
        node = node.get(key) if isinstance(node, dict) else None
    return node


def _build_paginator(pg: dict[str, Any]) -> tuple[BasePaginator, dict[str, Any]]:
    """Map a `data_source.rest.pagination` block onto a dlt paginator, bounded by
    `max_pages` (a misbehaving API can never hang a query).
    Returns the paginator and any extra request params it needs (page-size for
    the page_number style, which dlt's PageNumberPaginator does not itself send).

    `max_pages` is enforced natively where the paginator supports a cap
    (`maximum_page`/`maximum_offset`) and, for cursor/link styles that have no
    native cap, by the page counter in `_paginate` — belt and braces."""
    style = pg.get("style")
    max_pages = int(pg.get("max_pages", 0))
    page_size = int(pg.get("page_size", _DEFAULT_PAGE_SIZE))
    extra_params: dict[str, Any] = {}

    if style == "page_number":
        start_page = int(pg.get("start_page", 1))
        extra_params[pg.get("size_param", "limit")] = page_size
        return (
            PageNumberPaginator(
                base_page=start_page,
                page_param=pg.get("page_param", "page"),
                total_path=None,
                maximum_page=start_page + max_pages - 1,
            ),
            extra_params,
        )
    if style == "offset_limit":
        return (
            OffsetPaginator(
                limit=page_size,
                offset_param=pg.get("offset_param", "offset"),
                limit_param=pg.get("size_param", "limit"),
                total_path=None,
                maximum_offset=max_pages * page_size,
            ),
            extra_params,
        )
    if style == "cursor":
        cursor_field = pg.get("cursor_field")
        if not cursor_field:
            raise ConnectorError(
                "rest pagination style 'cursor' requires a 'cursor_field' (the response "
                "field holding the next-page token)"
            )
        return (
            JSONResponseCursorPaginator(
                cursor_path=str(cursor_field), cursor_param=pg.get("cursor_param", "cursor")
            ),
            extra_params,
        )
    if style == "link_header":
        return HeaderLinkPaginator(), extra_params
    raise ConnectorError(
        f"unsupported rest pagination style {style!r}; expected one of "
        f"page_number / offset_limit / cursor / link_header"
    )


def _records_to_batch(records: list[dict[str, Any]], columns: list[str]) -> pa.RecordBatch:
    """Materialize fetched JSON rows as an Arrow batch exposing exactly the
    source columns the planner will SELECT (`id_column` + mapped response
    fields). Missing fields become NULL; a wholly-absent field is typed as
    string so `con.register` yields a queryable (0-or-N row) view rather than a
    NULL-typed column DuckDB can choke on."""
    arrays: list[pa.Array] = []
    for col in columns:
        values = [rec.get(col) for rec in records]
        arr = pa.array(values)
        if pa.types.is_null(arr.type):
            arr = arr.cast(pa.string())
        arrays.append(arr)
    return pa.RecordBatch.from_arrays(arrays, names=columns)


def _build_auth(config: dict[str, Any]) -> AuthConfigBase | None:
    """Turn a resolved connection config's `auth` block into a dlt auth object.

    Credentials in `config` are already resolved from `${ENV_VAR}` templates by
    `security.credentials.resolve_connection_config` — this builder never sees a
    template and never logs a value. Shared by the source fetch and the action
    dispatch."""
    auth = (config.get("auth") or "none").strip().lower()
    if auth in ("none", ""):
        return None
    if auth == "bearer":
        token = config.get("token")
        if not token:
            raise ConnectorError("rest auth 'bearer' requires a 'token' in the connection config")
        return BearerTokenAuth(token=str(token))
    if auth == "api_key":
        api_key = config.get("api_key")
        header = config.get("api_key_header", "X-API-Key")
        if not api_key:
            raise ConnectorError(
                "rest auth 'api_key' requires an 'api_key' in the connection config"
            )
        return APIKeyAuth(name=str(header), api_key=str(api_key), location="header")
    if auth == "basic":
        username, password = config.get("username"), config.get("password")
        if not username or not password:
            raise ConnectorError(
                "rest auth 'basic' requires both 'username' and 'password' in the connection config"
            )
        return HttpBasicAuth(username=str(username), password=str(password))
    raise ConnectorError(
        f"unsupported rest auth {auth!r}; expected one of bearer / api_key / basic / none"
    )


class RestConnector(HenosisConnector):
    """One instance per attached `rest` connection. `connect` validates config
    and builds the authenticated dlt client; `fetch` maps a
    `data_source.rest` binding onto that client's paginated `.paginate(...)`."""

    type_name = "rest"

    def __init__(self) -> None:
        self._ctx: ConnectorContext | None = None
        self._client: RESTClient | None = None
        # entity_type -> its primary `data_source` binding dict (rest sub-block,
        # id_column, column_mapping), populated from ConnectorContext at connect
        # time so fetch can map a query onto the right endpoint.
        self._bindings: dict[str, dict[str, Any]] = {}

    def connect(self, ctx: ConnectorContext) -> None:
        config = ctx.connection
        base_url = config.get("url")
        if not base_url:
            raise ConnectorError(
                f"rest connection {ctx.connection_name!r} requires a 'url' (the API base URL)"
            )
        # Validate auth up front so a misconfigured connection fails fast at
        # attach/test time rather than at first query.
        auth = _build_auth(config)
        self._ctx = ctx
        self._client = RESTClient(base_url=str(base_url).rstrip("/") + "/", auth=auth)
        self._bindings = {b["entity_type"]: b for b in ctx.entity_bindings if "entity_type" in b}

    @property
    def base_url(self) -> str | None:
        return None if self._ctx is None else self._ctx.connection.get("url")

    def health_check(self) -> bool:
        """Reachability of the base URL. Uses the shared `_http_liveness` probe
        so a `rest` connection can pass `test_connection` before any binding
        exists (the Foundational checkpoint)."""
        from henosis.connectors.attach_base import _http_liveness

        if self._ctx is None:
            return False
        url = self._ctx.connection.get("url")
        if not url:
            return False
        timeout = float(self._ctx.connection.get("timeout_seconds", _DEFAULT_TIMEOUT_SECONDS))
        _http_liveness(str(url), timeout=timeout)  # raises OSError if unreachable
        return True

    @staticmethod
    def _expected_columns(id_column: str, column_mapping: dict[str, Any]) -> list[str]:
        """The raw response fields the planner will SELECT from the view — the
        `id_column` plus every directly-mapped source field. `expr:` mappings
        are unsupported over a REST view, so a non-string mapping value is
        skipped (rejected earlier by validate)."""
        cols = {id_column}
        cols.update(v for v in column_mapping.values() if isinstance(v, str))
        return sorted(cols)

    def _fetch_item(
        self, item_template: str, raw_id: str, root: str | None
    ) -> list[dict[str, Any]]:
        """GET the by-id endpoint for one raw id. A 404 yields no rows
        (→ EntityNotFound upstream); any other error status raises."""
        assert self._client is not None
        path = item_template.format(raw_id=raw_id, id=raw_id)
        try:
            resp = self._client.get(path)
            resp.raise_for_status()
        except requests.HTTPError as e:
            status = e.response.status_code if e.response is not None else None
            if status == 404:
                return []
            raise ConnectorError(f"rest item fetch {path!r} failed: {e}") from e
        data = _select_root(resp.json(), root)
        if isinstance(data, list):
            return [r for r in data if isinstance(r, dict)]
        return [data] if isinstance(data, dict) else []

    def _paginate(
        self, collection: str, pg: dict[str, Any], root: str | None
    ) -> list[dict[str, Any]]:
        """Iterate the collection endpoint, bounded by `max_pages`."""
        assert self._client is not None
        paginator, extra_params = _build_paginator(pg)
        max_pages = int(pg.get("max_pages", 0))
        records: list[dict[str, Any]] = []
        pages = 0
        for page in self._client.paginate(
            collection,
            params=extra_params or None,
            paginator=paginator,
            data_selector=root or None,
        ):
            records.extend(r for r in page if isinstance(r, dict))
            pages += 1
            if pages >= max_pages:
                break
        return records

    def fetch(self, request: FetchRequest) -> pa.RecordBatch:
        """Map the EntityType's `data_source.rest` binding onto the dlt client and
        return the fetched rows as an Arrow batch for `con.register(...)`. A
        by-id request (`get_entity`) uses the item endpoint when declared, else
        the bounded collection (the planner then filters by id over the view)."""
        if self._client is None:
            raise ConnectorError("rest connector used before connect()")
        binding = self._bindings.get(request.entity_type)
        if binding is None:
            raise ConnectorError(
                f"no rest source binding for EntityType {request.entity_type!r} on "
                f"connection {self._ctx.connection_name!r}"
                if self._ctx is not None
                else f"no rest source binding for EntityType {request.entity_type!r}"
            )
        rest_cfg = binding["rest"]
        columns = self._expected_columns(binding["id_column"], binding.get("column_mapping") or {})
        root = rest_cfg.get("root")

        item_template = rest_cfg.get("item")
        if request.ids and item_template:
            records: list[dict[str, Any]] = []
            for raw_id in request.ids:
                records.extend(self._fetch_item(str(item_template), str(raw_id), root))
        else:
            records = self._paginate(str(rest_cfg["collection"]), rest_cfg["pagination"], root)
        return _records_to_batch(records, columns)

    def sample(self, entity_type: str, max_pages: int = 1) -> list[dict[str, Any]]:
        """A bounded raw-record sample of an EntityType's collection, for the
        compile probe's mapped-field-presence check (probe.py).
        Returns the response rows as-is (not normalized to expected columns) so
        the probe can see which declared fields the API actually returns."""
        binding = self._bindings.get(entity_type)
        if binding is None:
            raise ConnectorError(f"no rest source binding for EntityType {entity_type!r}")
        rest_cfg = binding["rest"]
        pg = {**rest_cfg["pagination"], "max_pages": max_pages}
        return self._paginate(str(rest_cfg["collection"]), pg, rest_cfg.get("root"))

    def fetch_relationships(
        self, connection_name: str, relationship: str, since: datetime | None = None
    ) -> pa.RecordBatch:
        raise ConnectorError("rest relationship fetch is not yet implemented (US1)")


# The built-in fallback connectors, mirroring `duckdb_ext._BUILTIN` for the
# ATTACH path. Maps a type to its connector *class* — fallback connectors are
# stateful (see build_fallback_registry). `pi_web_api` lives in its own module
# but registers here, the single registry `get_fallback_connector` reads.
_BUILTIN: dict[str, type[HenosisConnector]] = {
    RestConnector.type_name: RestConnector,
    PiWebApiConnector.type_name: PiWebApiConnector,
}

_REGISTRY: dict[str, type[HenosisConnector]] = build_fallback_registry(_BUILTIN)

FALLBACK_TYPES = frozenset(_REGISTRY)


def get_fallback_connector(connection_type: str) -> type[HenosisConnector] | None:
    """The connector *class* registered for `connection_type`, or None if this
    type is not a fallback (Python-fetch) source. `registry.py` instantiates a
    fresh connector per attached connection and calls `connect`."""
    return _REGISTRY.get(connection_type)
