"""Data shapes and the structured error catalogue for the query engine."""

from __future__ import annotations

import dataclasses
import difflib
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


def options_hint(
    candidate: str, options: Iterable[str], *, label: str = "options", limit: int = 20
) -> str:
    """A ' — Did you mean X? Valid <label>: a, b, c' suffix for a not-found error.
    Surfacing the valid set (and the closest match) lets a wrong name/path self-
    correct in one turn instead of a guess-and-retry loop — the tokens spent here
    are repaid many times over in turns not taken. Empty string when there is
    nothing to suggest, so the caller can append it unconditionally."""
    opts = sorted(set(options))
    if not opts:
        return ""
    close = difflib.get_close_matches(candidate, opts, n=1)
    dym = f" Did you mean {close[0]!r}?" if close else ""
    shown = ", ".join(opts[:limit])
    more = f" (+{len(opts) - limit} more)" if len(opts) > limit else ""
    return f" —{dym} valid {label}: {shown}{more}"


@dataclass(frozen=True)
class FieldSelection:
    fields: list[str] | None = None


@dataclass(frozen=True)
class EntityFilters:
    """`properties` maps a field path to one of:
      - a scalar          → exact match
      - a list            → membership (IN) — multi-select facets
      - {"in": [...]}      → membership (explicit form)
      - {"gte"/"lte"/"gt"/"lt": v} → range
    Multiple paths combine with AND."""

    properties: dict[str, Any] | None = None


@dataclass(frozen=True)
class FacetValue:
    value: Any
    count: int


@dataclass(frozen=True)
class EntityGroup:
    """One bucket of a bounded group-by aggregation over a selected set
    (engine.aggregate). `key` is the group value, `count` the members, and
    `value` the applied aggregate of the metric (None for a plain count)."""

    key: Any
    count: int
    value: float | None = None


@dataclass(frozen=True)
class FacetValuesResult:
    """Distinct values of one field with counts — backs a filter facet's
    value picker (engine.get_facet_values)."""

    type: str
    field: str
    values: list[FacetValue] = dataclasses.field(default_factory=list)


@dataclass(frozen=True)
class Entity:
    type: str
    id: str
    identity: dict[str, Any] = field(default_factory=dict)
    state: dict[str, Any] = field(default_factory=dict)
    spatial: dict[str, Any] | None = None
    computed: dict[str, Any] | None = None


@dataclass(frozen=True)
class EntityList:
    items: list[Entity]
    total: int
    limit: int
    offset: int


@dataclass(frozen=True)
class PropertyDetail:
    name: str
    section: str
    value_type: str
    unit: str | None = None
    crs: str | None = None
    enum_values: list[str] | None = None
    derived: bool = False
    derived_from: dict[str, Any] | None = None
    description: str | None = None
    unique: bool = False
    streamed: bool = False
    """An observation read from a live stream (a topic binding)."""


@dataclass(frozen=True)
class RelationshipDetail:
    name: str
    target_type: str
    cardinality: str
    temporal: bool
    inverse: str | None = None
    target_types: list[str] | None = None
    kind: str | None = None
    pose: bool = False


@dataclass(frozen=True)
class EntityTypeSummary:
    name: str
    extends: str | None
    abstract: bool
    description: str | None = None


@dataclass(frozen=True)
class EntityTypeDetail(EntityTypeSummary):
    identity: list[PropertyDetail] = field(default_factory=list)
    state: list[PropertyDetail] = field(default_factory=list)
    observations: list[PropertyDetail] = field(default_factory=list)
    spatial: dict[str, Any] | None = None
    lifecycle: dict[str, Any] | None = None
    documents: list[dict[str, Any]] = field(default_factory=list)
    relationships: list[RelationshipDetail] = field(default_factory=list)
    has_data_source: bool = False


@dataclass(frozen=True)
class RelatedEntity:
    relationship: str
    target: Entity
    pose: dict[str, Any] | None = None


@dataclass(frozen=True)
class RelationshipResult:
    entity_id: str
    items: list[RelatedEntity] = field(default_factory=list)
    synced_at: str | None = None


@dataclass(frozen=True)
class DocumentResult:
    """get_document's result. Exactly one of `content`/`url` is populated:
    file-shaped bindings return bytes (size-capped — connectors/documents.py),
    url-shaped bindings return the source's URL as-is (the engine never
    fetches a URL)."""

    entity_id: str
    document: str
    media_type: str
    content: bytes | None = None
    url: str | None = None


@dataclass(frozen=True)
class EntityHistorySnapshot:
    """One calendar-aligned point in a get_entity_history() result — the
    same shape get_entity() would return for that EntityType at that
    instant, minus the id/type (constant across the series, hoisted onto
    EntityHistoryResult instead)."""

    at: datetime
    identity: dict[str, Any] = field(default_factory=dict)
    state: dict[str, Any] = field(default_factory=dict)
    spatial: dict[str, Any] | None = None


@dataclass(frozen=True)
class EntityHistoryResult:
    entity_id: str
    grain: str
    snapshots: list[EntityHistorySnapshot] = field(default_factory=list)


@dataclass(frozen=True)
class Observation:
    at: datetime
    value: Any


@dataclass(frozen=True)
class ObservationResult:
    entity_id: str
    property: str
    value_type: str
    points: list[Observation] = field(default_factory=list)
    crs: str | None = None


@dataclass(frozen=True)
class ConnectionSummary:
    name: str
    connection_type: str


@dataclass(frozen=True)
class ConnectionTestResult:
    name: str
    connection_type: str
    ok: bool
    message: str
    latency_ms: float
    # File-based sources only: the declared path and when anything under it last changed.
    location: str | None = None
    updated_at: str | None = None
    # Sources holding readings: the newest reading overall, and per reading name.
    data_until: str | None = None
    readings: dict[str, str] | None = None


class HenosisError(Exception):
    """Base of the engine's structured error catalogue. Every engine
    method raises from this catalogue rather than an ad hoc exception."""


class EntityNotFound(HenosisError):
    pass


class TypeNotFound(HenosisError):
    pass


class ConnectionNotFound(HenosisError):
    pass


class FieldNotFound(HenosisError):
    pass


class AmbiguousReference(HenosisError):
    """A name matched more than one entity; the message lists the candidates."""


class FieldNotSupported(HenosisError):
    """The field is real (declared on the EntityType) but there is no
    mechanism to resolve it — e.g. derived state, relationships/
    observations/documents, or a section-override binding."""


class DocumentNotFound(HenosisError):
    """The document is declared and bound, but no file/row exists for
    this entity in the source."""


class TemporalError(HenosisError):
    """An `at` point-in-time request against a primary binding that
    declares no valid_from_column/valid_to_column — the source has no
    versioning to resolve the request against."""


class ConnectorError(HenosisError):
    def __init__(self, message: str, *, cause: Exception | None = None) -> None:
        super().__init__(message)
        self.cause = cause


class NoDataAvailable(ConnectorError):
    """A file-shaped source has no file for the requested key: no recorded data, not a fault."""


class ActionNotSupported(HenosisError):
    """The action's bound connection type has no execute mechanism (only
    ATTACH-catalog types — sqlite/postgres/mysql — do in the prototype)."""


class ActionParameterError(HenosisError):
    """A perform_action call is missing a required parameter, passes an
    unknown one, or passes a value of the wrong declared type."""


class TraversalError(HenosisError):
    """Raised when a bounded traversal exceeds its hard caps (path length or
    per-hop result set)."""


class SelectionError(HenosisError):
    """A selection (CEL) expression failed to parse or evaluate. Observation
    predicates need a `has_obs(entity, prop)` guard for entities that may
    lack data."""


@dataclass(frozen=True)
class ActionResult:
    """Outcome of a routed action. `ok` is whether the source accepted the
    statement; `rows_affected` is DuckDB's changed-row count where the source
    reports one (None for a remote `_execute` pass-through, which returns no
    count). The prototype has no approval/audit layer yet."""

    action: str
    connection: str
    ok: bool
    subject_type: str | None = None
    subject_id: str | None = None
    rows_affected: int | None = None
    run_id: str | None = None
    status: str | None = None
    request_id: str | None = None


@dataclass(frozen=True)
class ActionParameterInfo:
    """One caller-supplied parameter of an action, mirroring the declared
    `ActionParameter` (ontology/models.py). `type` is one of
    string|integer|float|boolean; a form renders the input from it."""

    name: str
    type: str
    required: bool
    description: str | None = None


@dataclass(frozen=True)
class ActionInfo:
    """A declared action as seen by a caller building a form. `subject_target`
    is the list of EntityType names the subject may be (None = any concrete
    type); `subject_required` says whether a subject is mandatory. `parameters`
    are the caller-supplied inputs, in declaration order. `form` is the binding
    kind ("execute" | "python") for display only — never the routing target."""

    name: str
    owner_type: str | None
    subject_target: list[str] | None
    subject_required: bool
    form: str
    label: str | None = None
    parameters: list[ActionParameterInfo] = field(default_factory=list)
    description: str | None = None
    approval: str = "none"


@dataclass(frozen=True)
class TracedNode:
    id: str
    entity_type: str
    depth: int


@dataclass(frozen=True)
class TracedEdge:
    from_id: str
    to_id: str
    relationship: str


@dataclass(frozen=True)
class NetworkTrace:
    origin: str
    relationship: str
    nodes: list[TracedNode]
    edges: list[TracedEdge]
    truncated: str | None = None
    last_synced_at: datetime | None = None


@dataclass(frozen=True)
class ImpactNode:
    id: str
    entity_type: str
    side: str  # "origin" | "upstream" | "downstream"


@dataclass(frozen=True)
class ImpactTotal:
    entity_type: str
    count: int
    sums: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class NetworkImpact:
    """What loses its path through a network when `origin` goes out of service."""

    origin: str
    relationship: str
    nodes: list[ImpactNode]
    totals: list[ImpactTotal]
    rerouted: int
    truncated: bool = False
    last_synced_at: datetime | None = None


@dataclass(frozen=True)
class GraphNode:
    id: str
    entity_type: str


@dataclass(frozen=True)
class NetworkGraph:
    relationship: str | None
    nodes: list[GraphNode]
    edges: list[TracedEdge]
    truncated: str | None = None
    last_synced_at: datetime | None = None
