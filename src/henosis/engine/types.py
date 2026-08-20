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
    # dataclasses.field, qualified: the `field` attribute above shadows the
    # bare name inside this class body.
    values: list[FacetValue] = dataclasses.field(default_factory=list)


@dataclass(frozen=True)
class Entity:
    type: str
    id: str
    identity: dict[str, Any] = field(default_factory=dict)
    state: dict[str, Any] = field(default_factory=dict)
    spatial: dict[str, Any] | None = None
    # Per-entity values computed by a `select` projection — {column_name:
    # scalar}. None for every path that doesn't project (get_entity/
    # list_entities/get_relationships); a plain subset-`select` also leaves
    # it None.
    computed: dict[str, Any] | None = None


@dataclass(frozen=True)
class EntityList:
    items: list[Entity]
    total: int
    limit: int
    offset: int


# --- ontology introspection (list_types/get_type) ---


@dataclass(frozen=True)
class PropertyDetail:
    name: str
    section: str  # "identity" | "state" | "observations"
    value_type: str
    unit: str | None = None
    crs: str | None = None  # observations, value_type=geometry only
    enum_values: list[str] | None = None
    derived: bool = False
    # Provenance for a derived state attribute: the compiled `{inputs, expr}`
    # exactly as authored in YAML (see models.DerivedFrom) — `expr` is the
    # DuckDB scalar formula and each `inputs` entry names the observation
    # (Form A), reverse relationship (Form B), or sibling attribute (Form C)
    # that feeds it. Present only when `derived` is True; None for a
    # stored/sourced attribute.
    derived_from: dict[str, Any] | None = None
    # The property's `description:` as authored in YAML — what this field
    # means, for a person reading the model or an agent choosing between
    # fields. None when the model does not document it.
    description: str | None = None


@dataclass(frozen=True)
class RelationshipDetail:
    name: str
    # Primary/first target — for single-target consumers.
    target_type: str
    cardinality: str
    temporal: bool
    inverse: str | None = None
    # All targets for a POLYMORPHIC relationship; None = monomorphic
    # (i.e. just [target_type]).
    target_types: list[str] | None = None
    # Semantic class of the link (e.g. "network" = a flow/conveyance path a
    # Schematic widget can trace). None = ordinary relationship. Read
    # generically off the schema — no widget/engine code branches on a
    # relationship name.
    kind: str | None = None
    # Traversing this relationship also yields each target's pose in this
    # entity's local frame.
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


# --- get_relationships (outbound, current-value only) ---


@dataclass(frozen=True)
class RelatedEntity:
    relationship: str
    target: Entity
    # {"position": [x, y, z], "rotation": [rx, ry, rz]} in the source
    # entity's local frame — only when the relationship declares pose: true.
    pose: dict[str, Any] | None = None


@dataclass(frozen=True)
class RelationshipResult:
    entity_id: str
    items: list[RelatedEntity] = field(default_factory=list)
    # Set only when the result includes inbound edges (direction inbound/both):
    # the oldest sync_state watermark among the contributing bindings, ISO-8601
    # — inbound is graph-backed and "as of last sync", not live-federated.
    # None for pure-outbound results (live) or when never synced.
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


# --- get_entity_history (calendar-aligned snapshots, SCD2-versioned bindings only) ---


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
    grain: str  # "daily" | "monthly" | "yearly"
    snapshots: list[EntityHistorySnapshot] = field(default_factory=list)


# --- get_observations / get_latest_observation (file- and table-based bindings only) ---


@dataclass(frozen=True)
class Observation:
    at: datetime
    value: Any  # matches the property's declared value_type (float/int/bool/str/WKT-str)


@dataclass(frozen=True)
class ObservationResult:
    entity_id: str
    property: str
    value_type: str
    points: list[Observation] = field(default_factory=list)
    crs: str | None = None  # value_type=geometry only


# --- list_connections / test_connection (introspection/ops, REST+explorer only —
# not exposed as MCP tools, same precedent as get_observations/get_entity_history) ---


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


# --- perform_action (prototype — routed write to a source system) ------------


@dataclass(frozen=True)
class ActionResult:
    """Outcome of a routed action. `ok` is whether the source accepted the
    statement; `rows_affected` is DuckDB's changed-row count where the source
    reports one (None for a remote `_execute` pass-through, which returns no
    count). The prototype has no approval/audit layer yet."""

    action: str
    connection: str
    ok: bool
    # The distinguished subject the action acted on, or None for a subject-less
    # (global) action. subject_type is resolved from the subject id's prefix.
    subject_type: str | None = None
    subject_id: str | None = None
    rows_affected: int | None = None
    # Set only for a `python` (logic-component) action: the component's run id
    # and terminal status ("completed" | "running" | "failed"). A heavy/async
    # component returns "running" with a run_id to poll; sync returns
    # "completed". None for execute/rest actions.
    run_id: str | None = None
    status: str | None = None


# --- list_actions / describe_action (declared-action discovery) ---------------
# A read-only view of the compiled `actions` table so a caller (the Canvas's
# action-launcher widget, an agent) can render a parameter form and pick a valid
# subject without knowing any action by name in code. Omits the binding
# (`connection`/`execute`/`component`): a form needs only the caller's inputs.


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
    # Display-friendly name (e.g. "Raise work order"); None → prettify `name`.
    label: str | None = None
    parameters: list[ActionParameterInfo] = field(default_factory=list)
    description: str | None = None


# --- bounded network trace ---------------------------------------------------
# The Schematic widget's directed, single-relationship, depth-bounded trace
# over the graph edge index.


@dataclass(frozen=True)
class TracedNode:
    id: str
    entity_type: str
    depth: int  # 0 = origin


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
    # None = the whole reachable set is shown; "depth"/"count" = the view was
    # truncated by the depth bound or the node cap.
    truncated: str | None = None
    # sync_state.last_sync_at for the traversed relationship — backs the
    # "topology as of last sync" hint. None if never synced.
    last_synced_at: datetime | None = None


# The Graph/Schematic widgets' *un-centred* "show everything" data path.
# Unlike NetworkTrace this has no origin/depth — it is the induced subgraph
# over a node set (a whole relationship, or a filtered id set), read straight
# from the synced graph_edges index and so "as of last sync" too.


@dataclass(frozen=True)
class GraphNode:
    id: str
    entity_type: str


@dataclass(frozen=True)
class NetworkGraph:
    # The relationship traced, or None when every relationship is unioned
    # (the Graph widget's whole-neighbourhood view).
    relationship: str | None
    nodes: list[GraphNode]
    edges: list[TracedEdge]
    # None = the whole set is shown; "count" = capped at max_nodes.
    truncated: str | None = None
    # Oldest sync watermark across the involved relationship(s); None if
    # never synced. Backs the same "as of last sync" hint the Schematic shows.
    last_synced_at: datetime | None = None
