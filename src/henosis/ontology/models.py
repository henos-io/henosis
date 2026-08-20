"""Pydantic models for the henosis v0.3 YAML grammar.

Three resource types: Project, EntityType, Entity. Cross-document checks
(anything that needs to resolve a name against *other* documents) live in
validator.py, not here — these models only enforce what's knowable from a
single parsed document.
"""

from __future__ import annotations

import re
import warnings
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator, model_validator

# ---------------------------------------------------------------------------
# Shared constants
# ---------------------------------------------------------------------------

RESERVED_PROPERTY_NAMES = frozenset(
    {"type", "id", "external_ids", "metadata", "valid_from", "valid_to", "source", "t", "v"}
)

BUILTIN_BASE_TYPES = frozenset(
    {"PhysicalAsset", "Location", "Actor", "Event", "Document", "AbstractConcept"}
)

DataSourceSection = Literal["primary", "spatial", "state"]

_SNAKE_CASE_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_PASCAL_CASE_RE = re.compile(r"^[A-Z][A-Za-z0-9]*$")
_ENTITY_ID_RE = re.compile(r"^[a-z][a-z0-9_]*:[A-Za-z0-9][A-Za-z0-9_-]*$")
_DURATION_RE = re.compile(r"^\d+[smhdw]$")


def _check_no_reserved_names(names: Any, *, context: str) -> None:
    clashes = RESERVED_PROPERTY_NAMES & set(names)
    if clashes:
        raise ValueError(
            f"{context}: property name(s) {sorted(clashes)} are reserved "
            f"(see henosis_spec.md § Reserved keys) and cannot be used as "
            f"user-defined property names"
        )


class HenosisModel(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_default=True)


# ---------------------------------------------------------------------------
# Project manifest
# ---------------------------------------------------------------------------


class ConnectionType(StrEnum):
    sqlite = "sqlite"
    postgres = "postgres"
    mysql = "mysql"
    snowflake = "snowflake"
    bigquery = "bigquery"
    mongodb = "mongodb"
    mssql = "mssql"
    parquet_directory = "parquet_directory"
    csv = "csv"
    # Geospatial HTTP sources read through DuckDB's `spatial` extension (GDAL
    # OGR): `arcgis` = an ArcGIS MapServer/FeatureServer, `wfs` = an OGC WFS.
    # Table-function-shaped like csv/parquet_directory (no ATTACH catalog).
    arcgis = "arcgis"
    wfs = "wfs"
    rest = "rest"
    pi_web_api = "pi_web_api"
    mqtt = "mqtt"
    arrow_flight = "arrow_flight"
    adbc = "adbc"
    file = "file"


class Connection(HenosisModel):
    """Connection param shape is inherently type-specific — only DuckDB
    (via the compile probe) or a real connector can validate it meaningfully.
    This is the one deliberate `extra="allow"` exception in this module.
    """

    model_config = ConfigDict(extra="allow")

    type: ConnectionType
    path: str | None = None
    url: str | None = None
    host: str | None = None
    database: str | None = None
    auth: str | None = None


class OntologyConfig(HenosisModel):
    use_builtin: bool = True
    model_files: list[str] = Field(default_factory=list)


class InstancesConfig(HenosisModel):
    files: list[str] = Field(default_factory=list)


class McpServeConfig(HenosisModel):
    enabled: bool = True
    name: str | None = None


class ExplorerServeConfig(HenosisModel):
    enabled: bool = True
    port: int = 8000


class ServeConfig(HenosisModel):
    mcp: McpServeConfig = Field(default_factory=McpServeConfig)
    explorer: ExplorerServeConfig = Field(default_factory=ExplorerServeConfig)


class SecretsBackendName(StrEnum):
    env = "env"
    vault = "vault"
    # Snowpark Container Services: resolves ${VAR} from Snowflake SECRET objects
    # mounted into the engine container.
    snowflake = "snowflake"


class VaultSecurityConfig(HenosisModel):
    address: str | None = None
    token: str | None = None


class SecurityConfig(HenosisModel):
    """Selects which secrets backend resolves `${ENV_VAR}` credential
    templates (env by default, or vault)."""

    secrets_backend: SecretsBackendName = SecretsBackendName.env
    vault: VaultSecurityConfig | None = None


class Project(HenosisModel):
    type: str = "Project"
    name: str
    version: str
    description: str | None = None
    connections: dict[str, Connection] = Field(default_factory=dict)
    ontology: OntologyConfig = Field(default_factory=OntologyConfig)
    instances: InstancesConfig = Field(default_factory=InstancesConfig)
    serve: ServeConfig = Field(default_factory=ServeConfig)
    security: SecurityConfig = Field(default_factory=SecurityConfig)
    # Project-local logic components, name → "module.path:ClassName", imported
    # with the project directory on sys.path. Registers an in-repo, non-installed
    # project's components into the serving process; a pip-installed deployment
    # uses a `henosis.components` entry point instead. See components/registry.py.
    components: dict[str, str] = Field(default_factory=dict)

    @field_validator("type")
    @classmethod
    def _type_literal(cls, v: str) -> str:
        if v != "Project":
            raise ValueError(f"Project document must have type: Project, got {v!r}")
        return v

    @field_validator("name")
    @classmethod
    def _snake_case_name(cls, v: str) -> str:
        if not _SNAKE_CASE_RE.fullmatch(v):
            raise ValueError(f"Project.name must be snake_case, got {v!r}")
        return v

    @field_validator("version")
    @classmethod
    def _semver(cls, v: str) -> str:
        if not re.match(r"^\d+\.\d+\.\d+", v):
            raise ValueError(f"Project.version must start with a semver triple (X.Y.Z), got {v!r}")
        return v

    @field_validator("connections")
    @classmethod
    def _connection_names_snake_case(cls, v: dict[str, Connection]) -> dict[str, Connection]:
        bad = [name for name in v if not _SNAKE_CASE_RE.fullmatch(name)]
        if bad:
            raise ValueError(f"connection name(s) must be snake_case: {bad}")
        return v

    @field_validator("components")
    @classmethod
    def _component_specs(cls, v: dict[str, str]) -> dict[str, str]:
        bad_names = [name for name in v if not _SNAKE_CASE_RE.fullmatch(name)]
        if bad_names:
            raise ValueError(f"component name(s) must be snake_case: {bad_names}")
        bad_specs = [name for name, spec in v.items() if spec.count(":") != 1]
        if bad_specs:
            raise ValueError(
                f"component(s) must map to a 'module.path:ClassName' spec: {bad_specs}"
            )
        return v


# ---------------------------------------------------------------------------
# EntityType — identity / spatial / relationships / observations / state /
# documents / lifecycle
# ---------------------------------------------------------------------------


class PropertyType(StrEnum):
    string = "string"
    integer = "integer"
    float = "float"
    boolean = "boolean"
    date = "date"
    datetime = "datetime"
    enum = "enum"


class IdentityProperty(HenosisModel):
    type: PropertyType
    required: bool = False
    unique: bool = False
    unit: str | None = None
    values: list[str] | None = None
    description: str | None = None

    @model_validator(mode="after")
    def _enum_needs_values(self) -> IdentityProperty:
        if self.type == PropertyType.enum and not self.values:
            raise ValueError("identity property type=enum requires `values`")
        if self.type != PropertyType.enum and self.values is not None:
            raise ValueError("`values` is only valid when type=enum")
        return self


class GeometryType(StrEnum):
    point = "point"
    linestring = "linestring"
    polygon = "polygon"
    trajectory = "trajectory"
    volume = "volume"
    none = "none"


class SpatialFrame(StrEnum):
    geographic = "geographic"
    local = "local"


class SpatialConfig(HenosisModel):
    geometry: GeometryType
    frame: SpatialFrame = SpatialFrame.geographic
    # geographic frame only; defaulted there, forbidden for local frames
    # (a model-local coordinate system has no CRS by definition).
    crs: str | None = None
    # local frame only — names the cardinality-one relationship on this
    # EntityType whose target entity's model document defines the
    # coordinate frame (e.g. a Defect positioned on its asset's 3D model).
    frame_of: str | None = None

    @model_validator(mode="after")
    def _frame_consistency(self) -> SpatialConfig:
        if self.frame is SpatialFrame.local:
            if self.frame_of is None:
                raise ValueError("spatial.frame_of is required when frame: local")
            if self.crs is not None:
                raise ValueError("spatial.crs is not valid when frame: local")
        else:
            if self.frame_of is not None:
                raise ValueError("spatial.frame_of is only valid when frame: local")
            if self.crs is None:
                self.crs = "EPSG:4326"
        return self


class Cardinality(StrEnum):
    one = "one"
    many = "many"


class RelationshipDecl(HenosisModel):
    # A single EntityType name, or a list for a POLYMORPHIC link whose
    # instances may point at any of several types. With a list, the binding's
    # FK/via_to column holds fully-qualified ids (each id's own prefix names
    # its type) and omits id_prefix/via_to_prefix — see
    # _validate_relationship_binding.
    target: str | list[str]
    cardinality: Cardinality = Cardinality.one
    temporal: bool = True
    inverse: str | None = None
    # Semantic class of the link, declaration-level rather than a binding
    # attribute. Optional; absent = an ordinary relationship. `network` marks a
    # flow/conveyance path a Schematic widget can trace directionally, and is the
    # only value any widget interprets. Free string.
    kind: str | None = None
    # Instances also carry the *target's* pose (position + rotation) in
    # *this* entity's local model/scene frame. Bound via the relationship
    # binding's pose_column.
    pose: bool = False
    description: str | None = None

    @field_validator("target")
    @classmethod
    def _target_pascal_case(cls, v: str | list[str]) -> str | list[str]:
        names = v if isinstance(v, list) else [v]
        if isinstance(v, list) and len(names) < 2:
            raise ValueError(
                "a list `target` is for polymorphic relationships and must name at "
                "least two EntityTypes; use a plain string for a single target"
            )
        for name in names:
            if not _PASCAL_CASE_RE.fullmatch(name):
                raise ValueError(
                    f"relationship target must be a PascalCase EntityType name, got {name!r}"
                )
        return v

    @property
    def targets(self) -> list[str]:
        """The target EntityType name(s), always as a list (one entry for a
        monomorphic relationship)."""
        return self.target if isinstance(self.target, list) else [self.target]

    @property
    def is_polymorphic(self) -> bool:
        return isinstance(self.target, list)

    @model_validator(mode="after")
    def _network_kind_wants_inverse(self) -> RelationshipDecl:
        # A flow path is directional but should stay traversable both ways, so
        # `kind: network` without an inverse warns rather than errors.
        if self.kind == "network" and self.inverse is None:
            warnings.warn(
                f"relationship with kind: network to {self.target!r} declares no "
                "inverse; inbound traversal will be unavailable for it",
                stacklevel=2,
            )
        return self


class FileDocumentSource(HenosisModel):
    """File-shaped document binding: bytes read through a byte-store
    connection (type `file` today; future stores like s3 register a reader
    in connectors/documents.py). `path_template` may reference
    `{entity_id}` (escaped like observation paths) or be a constant path —
    a constant means every instance shares one document (e.g. one asset
    model for the whole type)."""

    connection: str
    path_template: str


class TableDocumentSource(HenosisModel):
    """Table/URL-shaped document binding: a row per entity holding a URL
    returned as-is — the engine never fetches it (retrieval raises
    NotImplementedError until a slice needs it)."""

    connection: str
    table: str
    entity_id_column: str
    url_column: str


def _validate_document_source(raw: Any) -> Any:
    if not isinstance(raw, dict):
        return raw
    present = set(raw) - {"connection"}
    if present == {"path_template"}:
        return raw
    if present == {"table", "entity_id_column", "url_column"}:
        return raw
    raise ValueError(
        "document data_source must match exactly one binding shape "
        "(file: path_template; table: table+entity_id_column+url_column) — "
        f"got keys {sorted(present)}"
    )


DocumentDataSourceField = Annotated[
    FileDocumentSource | TableDocumentSource, BeforeValidator(_validate_document_source)
]


class DocumentDecl(HenosisModel):
    media_type: str
    cardinality: Cardinality = Cardinality.one
    # Optional: omitted = declared but not retrievable yet (get_document
    # raises FieldNotSupported).
    data_source: DocumentDataSourceField | None = None


class LifecycleConfig(HenosisModel):
    tracked: bool = False
    states: list[str] = Field(default_factory=list)


class StateValueType(StrEnum):
    enum = "enum"
    float = "float"
    integer = "integer"
    boolean = "boolean"
    string = "string"


# --- columns: bare column name vs. {expr: "..."} ---------------------------


class ExprColumn(HenosisModel):
    expr: str


def _validate_column_mapping(raw: Any) -> Any:
    if isinstance(raw, dict) and "expr" not in raw:
        raise ValueError(
            "column mapping dict must be `{expr: <sql>}` — did you mean to write "
            "a bare column name instead of a mapping? see henosis_spec.md § EntityType"
        )
    return raw


ColumnMapping = Annotated[str | ExprColumn, BeforeValidator(_validate_column_mapping)]


# --- relationship binding: simple FK vs. via_table --------------------------


class SimpleRelBinding(HenosisModel):
    column: str
    # Omitted for a polymorphic (list) `target`: the column then holds a
    # fully-qualified id whose own prefix names its type. Cross-checked
    # against the relationship declaration in validator._check_relationship_targets.
    id_prefix: str | None = None
    valid_from_column: str | None = None
    valid_to_column: str | None = None
    pose_column: str | None = None


class ViaTableRelBinding(HenosisModel):
    via_table: str
    via_from_column: str
    via_to_column: str
    via_from_prefix: str
    # Omitted for a polymorphic (list) `target` — via_to_column holds
    # fully-qualified ids. See SimpleRelBinding.id_prefix.
    via_to_prefix: str | None = None
    valid_from_column: str | None = None
    valid_to_column: str | None = None
    pose_column: str | None = None


def _validate_relationship_binding(raw: Any) -> Any:
    if not isinstance(raw, dict):
        return raw
    is_simple = "column" in raw
    is_via = "via_table" in raw
    if is_simple and is_via:
        raise ValueError(
            "relationship binding cannot mix simple FK keys (column, id_prefix, ...) "
            "with join-table keys (via_table, ...) — see henosis_spec.md § EntityType, "
            "'Binding' relationships block"
        )
    if not is_simple and not is_via:
        raise ValueError(
            "relationship binding must declare either `column` (simple FK) or "
            "`via_table` (join table) — see henosis_spec.md § EntityType, "
            "'Binding' relationships block"
        )
    return raw


RelationshipBindingField = Annotated[
    SimpleRelBinding | ViaTableRelBinding, BeforeValidator(_validate_relationship_binding)
]


# --- data_source (primary binding) + section overrides ----------------------


class SectionOverrideDataSource(HenosisModel):
    connection: str
    table: str
    join_on: str
    columns: dict[str, ColumnMapping] = Field(default_factory=dict)


class EntityDataSource(HenosisModel):
    connection: str
    # Exactly one binding form: `table` (ATTACH-catalog source) OR `rest`
    # (a rest-typed connection — rows fetched from a JSON-over-HTTP API and
    # materialized into an in-memory view). The `rest:` sub-block stays loosely
    # typed and is parsed by the connector; its required keys (`collection`,
    # `pagination.style`, `pagination.max_pages`) and field presence are validated
    # by the compile probe (probe.py).
    table: str | None = None
    rest: dict[str, Any] | None = None
    id_column: str
    id_prefix: str
    columns: dict[str, ColumnMapping] = Field(default_factory=dict)
    relationships: dict[str, RelationshipBindingField] = Field(default_factory=dict)
    spatial: SectionOverrideDataSource | None = None
    state: SectionOverrideDataSource | None = None
    # Optional: declares this table SCD2-versioned (multiple rows per id_column,
    # current row has valid_to NULL), the same valid_from_column/valid_to_column
    # pattern SimpleRelBinding uses for temporal relationships. Backs
    # point-in-time (`at`) queries. Primary section only — section overrides
    # don't support it.
    valid_from_column: str | None = None
    valid_to_column: str | None = None

    @model_validator(mode="after")
    def _table_xor_rest(self) -> EntityDataSource:
        has_table = self.table is not None
        has_rest = self.rest is not None
        if has_table and has_rest:
            raise ValueError(
                "data_source declares both `table` and `rest` — a binding uses exactly "
                "one form (an ATTACH-catalog `table` or a `rest` sub-block); see "
                "henosis_spec.md § REST source binding"
            )
        if not has_table and not has_rest:
            raise ValueError(
                "data_source must declare either `table` (ATTACH-catalog source) or "
                "`rest` (a rest-typed connection) — see henosis_spec.md § REST source binding"
            )
        collection = self.rest.get("collection") if self.rest is not None else None
        if has_rest and not (isinstance(collection, str) and collection):
            raise ValueError(
                "data_source.rest requires a non-empty `collection` (the GET collection "
                "endpoint path) — see henosis_spec.md § REST source binding"
            )
        return self


# --- derived_from: Form A (observation aggregate) vs. Form B (reverse rel) --


class DerivedInputFormA(HenosisModel):
    observation: str
    # Required for the windowed aggregates; ignored (and optional) for
    # `agg: latest`, which reads the single most-recent value.
    window: str | None = None
    agg: str
    default: float | int | bool | str

    @model_validator(mode="after")
    def _window_rules(self) -> DerivedInputFormA:
        if self.agg == "latest":
            return self  # current value — no window
        if self.window is None:
            raise ValueError(f"window is required for agg={self.agg!r} (only 'latest' omits it)")
        if not _DURATION_RE.fullmatch(self.window):
            raise ValueError(f"window must match '<int>[smhdw]', e.g. '30d', got {self.window!r}")
        return self


_ATTRIBUTE_PATH_RE = re.compile(r"^(identity|state)\.[a-z_][a-z0-9_]*$")


class DerivedInputFormC(HenosisModel):
    """Form C — bind a *sourced* identity/state attribute of the same entity
    into a derived expr, so a metric can combine a live observation with a
    static limit (e.g. `latest(inlet_pressure) / mawp_kpa`). The attribute must
    be column-sourced (not itself derived); validated cross-document in
    validator.py."""

    attribute: str
    default: float | int | bool | str

    @field_validator("attribute")
    @classmethod
    def _attribute_path(cls, v: str) -> str:
        if not _ATTRIBUTE_PATH_RE.fullmatch(v):
            raise ValueError(
                f"attribute must be 'identity.<field>' or 'state.<field>', got {v!r}"
            )
        return v


class DerivedInputFormB(HenosisModel):
    from_: str = Field(alias="from")
    filter: str
    window: str
    agg: str
    default: float | int | bool | str

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    @field_validator("window")
    @classmethod
    def _window_format(cls, v: str) -> str:
        if not _DURATION_RE.fullmatch(v):
            raise ValueError(f"window must match '<int>[smhdw]', e.g. '90d', got {v!r}")
        return v


def _validate_derived_input(raw: Any) -> Any:
    if not isinstance(raw, dict):
        return raw
    forms = [k for k in ("observation", "from", "attribute") if k in raw]
    if len(forms) != 1:
        raise ValueError(
            "derived_from input must declare exactly one of `observation` (Form A), "
            "`from` (Form B), or `attribute` (Form C) — see henosis_spec.md "
            f"§ Derived state; got {sorted(forms)}"
        )
    return raw


DerivedInputField = Annotated[
    DerivedInputFormA | DerivedInputFormB | DerivedInputFormC,
    BeforeValidator(_validate_derived_input),
]


class DerivedFrom(HenosisModel):
    inputs: dict[str, DerivedInputField]
    expr: str


class StateProperty(HenosisModel):
    value_type: StateValueType
    values: list[str] | None = None
    description: str | None = None
    derived_from: DerivedFrom | None = None

    @model_validator(mode="after")
    def _enum_needs_values(self) -> StateProperty:
        if self.value_type == StateValueType.enum and not self.values:
            raise ValueError("state property value_type=enum requires `values`")
        if self.value_type != StateValueType.enum and self.values is not None:
            raise ValueError("`values` is only valid when value_type=enum")
        return self


# --- observations.<property>.data_source: four mutually exclusive shapes ---


class FileObservationSource(HenosisModel):
    connection: str
    path_template: str
    timestamp_column: str
    value_column: str


class TableObservationSource(HenosisModel):
    """A table (or view/query) holding one property's time-series rows for
    many entities, scoped to one entity via `entity_id_column` — the
    table-based counterpart to `FileObservationSource`'s per-entity file,
    for observation data living in a normal SQL-queryable connection
    (postgres today; any future DuckDB-extension-backed source, e.g.
    Snowflake/BigQuery, the moment its connection type lands). One table
    per property, same scoping granularity as the file shape — a single
    long-format table holding many properties is a plausible future
    extension, not this one.
    """

    connection: str
    table: str
    entity_id_column: str
    timestamp_column: str
    value_column: str


class TagTemplateObservationSource(HenosisModel):
    connection: str
    tag_template: str


class AfObservationSource(HenosisModel):
    connection: str
    af_database: str
    af_element_template: str
    af_id_attribute: str
    af_attribute: str


class TopicObservationSource(HenosisModel):
    connection: str
    topic_template: str
    retain_hours: int = 24


_OBS_SHAPE_REQUIRED: dict[str, frozenset[str]] = {
    "file": frozenset({"path_template", "timestamp_column", "value_column"}),
    "table": frozenset({"table", "entity_id_column", "timestamp_column", "value_column"}),
    "tag": frozenset({"tag_template"}),
    "af": frozenset({"af_database", "af_element_template", "af_id_attribute", "af_attribute"}),
    "topic": frozenset({"topic_template"}),
}
_OBS_SHAPE_OPTIONAL: dict[str, frozenset[str]] = {
    "file": frozenset(),
    "table": frozenset(),
    "tag": frozenset(),
    "af": frozenset(),
    "topic": frozenset({"retain_hours"}),
}


def _validate_observation_source(raw: Any) -> Any:
    if not isinstance(raw, dict):
        return raw
    present = set(raw) - {"connection"}
    matches = [
        name
        for name in _OBS_SHAPE_REQUIRED
        if present == (_OBS_SHAPE_REQUIRED[name] | (_OBS_SHAPE_OPTIONAL[name] & present))
        and _OBS_SHAPE_REQUIRED[name] <= present
    ]
    if len(matches) != 1:
        raise ValueError(
            "observation data_source must match exactly one binding shape "
            "(file: path_template+timestamp_column+value_column; "
            "table: table+entity_id_column+timestamp_column+value_column; "
            "tag: tag_template; "
            "af: af_database+af_element_template+af_id_attribute+af_attribute; "
            f"topic: topic_template[+retain_hours]) — got keys {sorted(present)}"
        )
    return raw


_ObservationDataSource = (
    FileObservationSource
    | TableObservationSource
    | TagTemplateObservationSource
    | AfObservationSource
    | TopicObservationSource
)
ObservationDataSourceField = Annotated[
    _ObservationDataSource, BeforeValidator(_validate_observation_source)
]


class ObservationProperty(HenosisModel):
    value_type: Literal["float", "integer", "boolean", "string", "geometry"]
    # geometry only, sibling of value_type (not nested in data_source) — a
    # continuous position stream (e.g. vehicle GPS), always a point value per
    # timestamp, a different update pattern from spatial:'s versioned footprint.
    crs: str | None = None
    unit: str | None = None
    range: tuple[float, float] | None = None
    description: str | None = None
    # Optional: required unless instances supply values inline instead.
    data_source: ObservationDataSourceField | None = None

    @model_validator(mode="after")
    def _crs_only_for_geometry(self) -> ObservationProperty:
        if self.value_type == "geometry":
            if self.crs is None:
                self.crs = "EPSG:4326"
        elif self.crs is not None:
            raise ValueError("`crs` is only valid when value_type=geometry")
        return self


# ---------------------------------------------------------------------------
# actions (prototype — routed writes to a source system)
# ---------------------------------------------------------------------------


class ActionParameter(HenosisModel):
    """One declared input to an action verb. Kept deliberately small for the
    prototype — a scalar type + whether it's required. Values are bound into
    the action's `execute` statement as SQL literals (see engine.perform_action)."""

    type: Literal["string", "integer", "float", "boolean"] = "string"
    required: bool = False
    description: str | None = None


class ActionExecuteSource(HenosisModel):
    """Binds an action to a statement run on an *ATTACH-catalog* connection
    (sqlite/postgres/mysql). `execute` is a statement template — a `CALL
    my_proc(...)` or any write SQL — whose `{entity_id}` and `{param}`
    placeholders are substituted with SQL literals at dispatch time. For a
    postgres/mysql connection the statement runs on the remote server via the
    extension's `<type>_execute` pass-through; for sqlite it runs directly
    against `<connection>.<table>`."""

    connection: str
    execute: str


class ActionPythonSource(HenosisModel):
    """Binds an action to a declared **logic component**. Unlike
    `execute`/`rest`, it targets no source connection: the named `component`
    (a `henosis.components` entry point) runs in the data plane, reads the
    ontology through a read-only engine handle, and writes the `output` store
    it owns — which then federates back in as an ordinary source. henosis
    stores nothing itself; the component is authoritative for what it computed.
    Suited to compute too complex for SQL — recursive traversal, a solver, an
    ML step — that a `derived_from` expr or an `execute` proc can't express."""

    component: str
    output: str


ActionSource = Annotated[
    ActionExecuteSource | ActionPythonSource,
    Field(union_mode="left_to_right"),
]


class TraverseInputForm(HenosisModel):
    """Action-input Form C: hop one *outbound* relationship from the acting
    entity, read the named observation on each target (latest value), and
    combine across targets with `agg`. For a cardinality-one hop (e.g. a well's
    export pipeline) that's just the single target's latest reading; for
    cardinality-many it aggregates. The outbound-traversal counterpart to
    derived_from's own-observation (Form A) and reverse-relationship (Form B)
    inputs — actions only, not state.derived_from."""

    traverse: str  # an outbound relationship declared + bound on this EntityType
    observation: str  # an observation property on the target EntityType
    agg: Literal["sum", "avg", "min", "max", "count"] = "sum"
    default: float | int | bool | str
    description: str | None = None


def _validate_action_input(raw: Any) -> Any:
    if not isinstance(raw, dict):
        return raw
    forms = [k for k in ("traverse", "from", "observation") if k in raw]
    # `traverse` + `observation` co-occur in Form C, so a Form-C dict also
    # contains "observation" — disambiguate by preferring `traverse`/`from`.
    if "traverse" in raw or "from" in raw or "observation" in raw:
        return raw
    raise ValueError(
        "action input must declare `traverse` (outbound-relationship form), "
        "`from` (reverse-relationship form), or `observation` (own-observation "
        f"form) — got keys {sorted(raw)}, matched {forms}"
    )


# Forms A (observation) / B (from) reuse the derived_from input models exactly;
# Form C (traverse) is action-only. Union order matters: TraverseInputForm is
# tried first so a `traverse`+`observation` dict doesn't bind as Form A.
ActionInputField = Annotated[
    TraverseInputForm | DerivedInputFormB | DerivedInputFormA,
    BeforeValidator(_validate_action_input),
]

_ACTION_RESERVED_NAMES = frozenset(
    {"entity_id", "entity_raw_id", "subject_id", "subject_raw_id"}
)


class SubjectSpec(HenosisModel):
    """The distinguished entity an action acts on — a sibling of `parameters`,
    not one of them. It feeds the `{subject_id}` / `{subject_raw_id}`
    placeholders and is the anchor engine-resolved `inputs` aggregate against.

    `target` constrains the subject's EntityType: a single name, a list (a
    polymorphic subject — e.g. `[Well, Pipeline, Defect]`), or None (any
    concrete type, subject-type inferred from the dispatched id's prefix).
    `required: false` makes the subject optional; omitting the whole `subject:`
    block makes an action subject-less (a global verb). A **single known
    target** is required to use `inputs` or the `{subject_raw_id}` placeholder
    — the id-prefix strip and observation lookup need one primary binding;
    validator.py enforces this rather than failing at dispatch."""

    target: str | list[str] | None = None
    required: bool = True
    description: str | None = None

    def target_types(self) -> list[str]:
        """`target` normalised to a list ([] = any concrete type)."""
        if self.target is None:
            return []
        return [self.target] if isinstance(self.target, str) else list(self.target)


class ActionDecl(HenosisModel):
    """A routed write verb — henosis dispatches it and returns the source's
    response; nothing is stored here. This is the prototype slice:
    DuckDB-connector `execute` binding (or a `component` binding), no
    approval flow / audit yet.

    Declared either under an `EntityType.actions` map (the owning type is the
    implicit `subject.target`) or as a top-level `Action` resource with an
    explicit `subject`. `parameters` are caller-supplied; `inputs` are
    *engine-resolved* from observation/relationship aggregates on the
    **subject** — the same grammar as a state property's `derived_from.inputs`.
    Both become `{name}` placeholders in `execute`, substituted as SQL
    literals. `inputs` let an action feed itself from live source data (e.g. a
    metered rate) rather than a hand-passed number.

    `subject` is optional here: under an EntityType it defaults (at compile) to
    that type; at top level, omitting it declares a subject-less global verb."""

    # Human-friendly display name (e.g. "Raise work order") shown in the UI's
    # action pickers; `name` stays the snake_case machine identifier. Optional —
    # a caller falls back to a prettified `name` when absent.
    label: str | None = None
    description: str | None = None
    subject: SubjectSpec | None = None
    parameters: dict[str, ActionParameter] = Field(default_factory=dict)
    inputs: dict[str, ActionInputField] = Field(default_factory=dict)
    data_source: ActionSource

    @model_validator(mode="after")
    def _placeholder_names_are_valid(self) -> ActionDecl:
        for label, names in (("parameter", self.parameters), ("input", self.inputs)):
            reserved = _ACTION_RESERVED_NAMES & set(names)
            if reserved:
                raise ValueError(
                    f"action {label} name(s) {sorted(reserved)} are reserved — "
                    f"{sorted(_ACTION_RESERVED_NAMES)} are bound automatically from the "
                    f"subject entity's id"
                )
        clash = set(self.parameters) & set(self.inputs)
        if clash:
            raise ValueError(
                f"action name(s) {sorted(clash)} are declared as both a parameter and an "
                f"input — each placeholder must resolve one way (caller-supplied or "
                f"engine-resolved)"
            )
        return self


class Action(ActionDecl):
    """A top-level action resource (`type: Action`) — the same verb body as an
    `EntityType.actions` entry, but decoupled from any one EntityType so the
    `subject` can be polymorphic, optional, or absent. Dispatched by name via
    `perform_action(action, subject_id=...)`; the subject's type is inferred
    from the dispatched id's prefix and checked against `subject.target`."""

    type: Literal["Action"] = "Action"
    name: str

    @field_validator("type")
    @classmethod
    def _type_literal(cls, v: str) -> str:
        if v != "Action":
            raise ValueError(f"Action document must have type: Action, got {v!r}")
        return v

    @field_validator("name")
    @classmethod
    def _name_snake_case(cls, v: str) -> str:
        if not _SNAKE_CASE_RE.match(v):
            raise ValueError(f"action name {v!r} must be snake_case")
        return v


# ---------------------------------------------------------------------------
# EntityType
# ---------------------------------------------------------------------------


class EntityType(HenosisModel):
    type: str = "EntityType"
    name: str
    extends: str
    description: str | None = None
    abstract: bool = False

    identity: dict[str, IdentityProperty] = Field(default_factory=dict)
    spatial: SpatialConfig | None = None
    relationships: dict[str, RelationshipDecl] = Field(default_factory=dict)
    observations: dict[str, ObservationProperty] = Field(default_factory=dict)
    state: dict[str, StateProperty] = Field(default_factory=dict)
    documents: dict[str, DocumentDecl] = Field(default_factory=dict)
    actions: dict[str, ActionDecl] = Field(default_factory=dict)
    lifecycle: LifecycleConfig | None = None

    data_source: EntityDataSource | None = None

    @field_validator("type")
    @classmethod
    def _type_literal(cls, v: str) -> str:
        if v != "EntityType":
            raise ValueError(f"EntityType document must have type: EntityType, got {v!r}")
        return v

    @field_validator("name", "extends")
    @classmethod
    def _pascal_case(cls, v: str) -> str:
        if not _PASCAL_CASE_RE.fullmatch(v):
            raise ValueError(f"must be PascalCase, got {v!r}")
        return v

    @model_validator(mode="after")
    def _no_reserved_property_names(self) -> EntityType:
        label = self.name
        _check_no_reserved_names(self.identity, context=f"EntityType[{label}].identity")
        _check_no_reserved_names(self.relationships, context=f"EntityType[{label}].relationships")
        _check_no_reserved_names(self.observations, context=f"EntityType[{label}].observations")
        _check_no_reserved_names(self.state, context=f"EntityType[{label}].state")
        _check_no_reserved_names(self.documents, context=f"EntityType[{label}].documents")
        return self

    @model_validator(mode="after")
    def _spatial_frame_of_names_relationship(self) -> EntityType:
        if self.spatial is None or self.spatial.frame_of is None:
            return self
        rel = self.relationships.get(self.spatial.frame_of)
        if rel is None:
            raise ValueError(
                f"EntityType[{self.name}].spatial.frame_of {self.spatial.frame_of!r} "
                "does not name a declared relationship"
            )
        if rel.cardinality is not Cardinality.one:
            raise ValueError(
                f"EntityType[{self.name}].spatial.frame_of {self.spatial.frame_of!r} "
                "must name a cardinality-one relationship (a point has exactly one frame)"
            )
        return self

    def iter_data_sources(
        self,
    ) -> list[tuple[DataSourceSection, EntityDataSource | SectionOverrideDataSource]]:
        """The primary binding plus any declared spatial/state overrides,
        as (section, binding) pairs. Empty list if this EntityType has no
        data_source at all (populated purely via hand-authored Entity
        documents instead). Shared by validator.py's cross-document checks
        and compiler.py's row mapping — the single source of truth for
        "what bindings does this EntityType have".
        """
        if self.data_source is None:
            return []
        sections: list[tuple[DataSourceSection, EntityDataSource | SectionOverrideDataSource]] = [
            ("primary", self.data_source)
        ]
        if self.data_source.spatial is not None:
            sections.append(("spatial", self.data_source.spatial))
        if self.data_source.state is not None:
            sections.append(("state", self.data_source.state))
        return sections


# ---------------------------------------------------------------------------
# Entity (hand-authored instance)
# ---------------------------------------------------------------------------


class RelationshipInstance(HenosisModel):
    target: str
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    properties: dict[str, Any] = Field(default_factory=dict)


class ObservationPoint(HenosisModel):
    t: datetime
    v: float | int | bool | str


class EntityMetadata(HenosisModel):
    source: str | None = None
    last_updated: datetime | None = None


class Entity(HenosisModel):
    # `type` names the EntityType this instance belongs to — NOT the literal
    # string "Entity". Document-level dispatch (Project | EntityType | Entity)
    # lives in loader.py, which inspects the raw `type:` value before ever
    # constructing a model.
    type: str
    id: str
    external_ids: dict[str, str] = Field(default_factory=dict)
    identity: dict[str, Any] = Field(default_factory=dict)
    spatial: dict[str, Any] | None = None
    relationships: dict[str, list[RelationshipInstance]] = Field(default_factory=dict)
    observations: dict[str, list[ObservationPoint]] = Field(default_factory=dict)
    documents: dict[str, str | list[str]] = Field(default_factory=dict)
    metadata: EntityMetadata | None = None

    @field_validator("type")
    @classmethod
    def _type_pascal_case(cls, v: str) -> str:
        if not _PASCAL_CASE_RE.fullmatch(v):
            raise ValueError(f"Entity.type must be a PascalCase EntityType name, got {v!r}")
        return v

    @field_validator("id")
    @classmethod
    def _id_shape(cls, v: str) -> str:
        if not _ENTITY_ID_RE.fullmatch(v):
            raise ValueError(
                f"Entity.id must be 'prefix:identifier' (e.g. 'well:HX-247'), got {v!r}"
            )
        return v

    @model_validator(mode="after")
    def _no_reserved_property_names(self) -> Entity:
        _check_no_reserved_names(self.identity, context=f"Entity[{self.id}].identity")
        _check_no_reserved_names(self.relationships, context=f"Entity[{self.id}].relationships")
        _check_no_reserved_names(self.observations, context=f"Entity[{self.id}].observations")
        _check_no_reserved_names(self.documents, context=f"Entity[{self.id}].documents")
        return self
