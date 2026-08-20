"""The Python-fallback connector runtime — for sources that are not
`ATTACH ... AS alias`-shaped (REST today; Arrow Flight / ADBC later).

Where an ATTACH connector (`connectors/attach_base.py`) hands DuckDB a live
catalog/table function to query in place, a fallback connector **fetches**
rows itself and registers them as an in-memory DuckDB view at query time
(`con.register(name, record_batch)`). The view is session-scoped and dropped
on close — nothing is written to `ontology.duckdb` (federation).

To keep `planner.py` source-agnostic, a fallback connection is still exposed
to the planner as an `AttachedConnection`: `ViewAttachedConnection.from_clause`
returns the registered view name, exactly as `CatalogAttachedConnection`
returns `alias.table`.
"""

from __future__ import annotations

import logging
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from importlib.metadata import entry_points
from typing import TYPE_CHECKING, Any

import duckdb

from henosis.connectors.attach_base import AttachedConnection

if TYPE_CHECKING:  # pyarrow is a transitive (duckdb) dep; keep the import lazy.
    import pyarrow as pa

logger = logging.getLogger(__name__)

# Third-party fallback connectors register here, mirroring
# attach_base.ATTACH_CONNECTORS_ENTRY_POINT_GROUP.
FALLBACK_CONNECTORS_ENTRY_POINT_GROUP = "henosis.connectors"


@dataclass
class ConnectorContext:
    """Everything a fallback connector needs to `connect()`. Credentials in
    `connection` are already resolved (see registry / security.credentials)."""

    connection_name: str
    connection: dict[str, Any]
    entity_bindings: list[dict[str, Any]] = field(default_factory=list)
    relationship_bindings: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class FetchRequest:
    """One query-time fetch. Constraints are pushed to the source where the
    API supports them and applied post-fetch otherwise (see the concrete
    connector); the result must always be bounded (`limit` + the binding's
    own page cap)."""

    entity_type: str
    ids: list[str] | None = None
    filters: Any | None = None
    fields: list[str] | None = None
    limit: int | None = None
    offset: int | None = None
    at: datetime | None = None


class HenosisConnector(ABC):
    """One implementation per non-ATTACH connection `type`. Registered as a
    built-in in `connectors/rest.py`'s registry, or by a third party via the
    `henosis.connectors` entry-point group."""

    type_name: str

    @abstractmethod
    def connect(self, ctx: ConnectorContext) -> None:
        """Prepare the connector for fetching (build the HTTP client/auth,
        validate config). Raise `ConnectorError` on unusable config."""

    @abstractmethod
    def fetch(self, request: FetchRequest) -> pa.RecordBatch:
        """Fetch the requested rows and return them as an Arrow RecordBatch
        for `con.register(...)`. Must be bounded."""

    @abstractmethod
    def fetch_relationships(
        self, connection_name: str, relationship: str, since: datetime | None = None
    ) -> pa.RecordBatch:
        """Fetch relationship edges (empty batch if this source has none)."""

    def health_check(self) -> bool:
        """Cheap liveness signal; default True. Override for a real probe."""
        return True

    def close(self) -> None:  # noqa: B027 — intentional concrete no-op default; override is optional
        """Release any client/session. Default no-op."""


@dataclass
class ViewAttachedConnection(AttachedConnection):
    """Adapter that lets a fetched-and-registered in-memory view masquerade as
    an attached connection so `planner.py` stays source-agnostic. The concrete
    connector registers one view per (connection, entity_type) via
    `register(...)` at query time and records the mapping here; `from_clause`
    returns the view name for that binding's source key."""

    # The live connector that fetches rows for this connection (set at attach
    # time); query-time fetch reaches it here and `round_trip_check`
    # delegates its liveness probe to it.
    connector: HenosisConnector | None = None
    # binding source key (e.g. the entity_type / collection) -> registered view name
    views: dict[str, str] = field(default_factory=dict)
    healthy: bool = True

    def register(
        self, con: duckdb.DuckDBPyConnection, source_key: str, batch: pa.RecordBatch
    ) -> str:
        """Register `batch` as a session view for `source_key`, returning the
        view name. Re-registering replaces the prior batch (query-time refresh).
        The source key (e.g. a REST collection path `/wells`) is sanitized into a
        bare SQL identifier — the planner splices the view name into a FROM clause
        unquoted, as it does an ATTACH alias."""
        safe = re.sub(r"\W+", "_", source_key).strip("_") or "view"
        view_name = self.views.get(source_key) or f"rest_view_{len(self.views)}_{safe}"
        con.register(view_name, batch)
        self.views[source_key] = view_name
        return view_name

    def from_clause(self, table: str) -> str:
        view = self.views.get(table)
        if view is None:
            # Not yet fetched — a caller must register() before querying. Naming
            # the missing source beats DuckDB's bare "table not found".
            raise KeyError(
                f"no registered REST view for source key {table!r}; "
                "the connector must fetch+register before the query builds its FROM clause"
            )
        return view

    def round_trip_check(self, con: duckdb.DuckDBPyConnection) -> None:
        # The real liveness probe lives on the connector (e.g. REST base-URL
        # reachability); health_check raises OSError itself when unreachable,
        # satisfying the `(duckdb.Error, OSError)` contract probe callers expect.
        if self.connector is not None:
            if not self.connector.health_check():
                raise OSError("fallback connection failed its health check")
            return
        if not self.healthy:
            raise OSError("fallback connection failed its health check")


def _discovered_fallback_connectors() -> dict[str, type[HenosisConnector]]:
    discovered: dict[str, type[HenosisConnector]] = {}
    for ep in entry_points(group=FALLBACK_CONNECTORS_ENTRY_POINT_GROUP):
        discovered[ep.name] = ep.load()
    return discovered


def build_fallback_registry(
    builtin: dict[str, type[HenosisConnector]],
) -> dict[str, type[HenosisConnector]]:
    """Merge `builtin` with entry-point-discovered fallback connectors —
    entry-point registrations win on a name collision (with a logged warning),
    the same precedence `attach_base.build_registry` gives ATTACH connectors.

    Unlike the stateless ATTACH connector singletons, fallback connectors are
    stateful (they hold the fetch client built in `connect`), so the registry
    maps a type to its connector *class* and `registry.py` instantiates one per
    attached connection."""
    registry = dict(builtin)
    for name, connector_cls in _discovered_fallback_connectors().items():
        if name in registry:
            logger.warning(
                "fallback connector %r registered via entry point overrides the built-in "
                "implementation",
                name,
            )
        registry[name] = connector_cls
    return registry
