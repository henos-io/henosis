"""Read/write interface to `<project>/.henosis/ontology.duckdb`'s ontology
tables — the only module that touches them directly. Owns all DDL and all
SQL; compiler.py contains no SQL of its own and calls the `insert_*`
functions here.

Two tiers, matters for `rebuild_ontology_schema`'s drop/create order
(DuckDB has no FK CASCADE — dropping a table another table still REFERENCES
raises a Catalog Error, verified empirically):

- Root tables: `connections`, `entity_types`, `project_settings` — nothing
  else they depend on. `project_settings` holds the one row of
  Project-level config (currently just `security.secrets_backend` and its
  Vault settings) that the engine session needs at ATTACH time without
  re-parsing the project's YAML — mirrors why `connections` itself is
  compiled once and re-read at query time instead.
- Child tables: everything else in the ontology proper, each with a
  `REFERENCES entity_types(name)` (and `entity_data_sources` additionally
  `REFERENCES connections(name)`).

`sync_state`/`graph_nodes`/`graph_edges` are separate: `CREATE ... IF NOT
EXISTS` only, never dropped by `rebuild_ontology_schema` — see
`ensure_sync_and_graph_tables`. That split is the entire reason
`sync_state` exists as its own table rather than a column on
`entity_data_sources`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import duckdb

DEFAULT_ONTOLOGY_SUBPATH = Path(".henosis") / "ontology.duckdb"


class StoreLockedError(OSError):
    """Another process holds DuckDB's single writer lock on the store. Caught
    by the CLI (cli/main.py) and reported as a one-line error."""


def default_ontology_path(project_dir: Path) -> Path:
    return project_dir / DEFAULT_ONTOLOGY_SUBPATH


def open_store(path: Path, *, read_only: bool = False) -> duckdb.DuckDBPyConnection:
    if not read_only:
        path.parent.mkdir(parents=True, exist_ok=True)
    try:
        return duckdb.connect(str(path), read_only=read_only)
    except duckdb.IOException as exc:
        # DuckDB allows one writer per database file, so a running `henosis
        # serve` blocks compile/sync. Its own error is a wall of lock detail —
        # say what to do about it instead.
        if "lock" not in str(exc).lower():
            raise
        raise StoreLockedError(
            f"{path} is locked by another henosis process — stop the running "
            f"`henosis serve` (or other writer) and try again. DuckDB allows "
            f"only one writer per store."
        ) from exc


# ---------------------------------------------------------------------------
# DDL
# ---------------------------------------------------------------------------

_DDL_CONNECTIONS = """
CREATE TABLE connections (
    name            TEXT PRIMARY KEY,
    connection_type TEXT NOT NULL,
    config          JSON NOT NULL
)
"""

_DDL_PROJECT_SETTINGS = """
CREATE TABLE project_settings (
    secrets_backend TEXT NOT NULL DEFAULT 'env',
    vault_address   TEXT,
    vault_token     TEXT
)
"""

_DDL_ENTITY_TYPES = """
CREATE TABLE entity_types (
    name        TEXT PRIMARY KEY,
    extends     TEXT,
    abstract    BOOLEAN NOT NULL DEFAULT false,
    description TEXT
)
"""

_DDL_ENTITY_PROPERTIES = """
CREATE TABLE entity_properties (
    entity_type_name TEXT NOT NULL REFERENCES entity_types(name),
    section         TEXT NOT NULL,
    name            TEXT NOT NULL,
    value_type      TEXT NOT NULL,
    required        BOOLEAN NOT NULL DEFAULT false,
    unique_prop     BOOLEAN NOT NULL DEFAULT false,
    unit            TEXT,
    crs             TEXT,
    enum_values     TEXT[],
    range_min       DOUBLE,
    range_max       DOUBLE,
    derived_from    JSON,
    data_source     JSON,
    description     TEXT,
    PRIMARY KEY (entity_type_name, section, name)
)
"""

_DDL_ENTITY_SPATIAL = """
CREATE TABLE entity_spatial (
    entity_type_name TEXT PRIMARY KEY REFERENCES entity_types(name),
    geometry        TEXT NOT NULL,
    frame           TEXT NOT NULL DEFAULT 'geographic',
    crs             TEXT,                   -- geographic frame only; NULL for local
    frame_of        TEXT                    -- local frame only: relationship name
)
"""

_DDL_ENTITY_LIFECYCLE = """
CREATE TABLE entity_lifecycle (
    entity_type_name TEXT PRIMARY KEY REFERENCES entity_types(name),
    tracked         BOOLEAN NOT NULL DEFAULT false,
    states          TEXT[] NOT NULL DEFAULT []::TEXT[]
)
"""

_DDL_ENTITY_DOCUMENTS = """
CREATE TABLE entity_documents (
    entity_type_name TEXT NOT NULL REFERENCES entity_types(name),
    name            TEXT NOT NULL,
    media_type      TEXT NOT NULL,
    cardinality     TEXT NOT NULL DEFAULT 'one',
    data_source     JSON,                   -- file/table document binding
                                            --   (henosis_spec.md § documents);
                                            --   NULL = declared, not retrievable
    PRIMARY KEY (entity_type_name, name)
)
"""

_DDL_ACTIONS = """
CREATE TABLE actions (
    name             TEXT NOT NULL,               -- globally unique verb name
    owner_type       TEXT REFERENCES entity_types(name),  -- declaring EntityType;
                                                  --   NULL = top-level `Action`
    subject_target   JSON,                        -- allowed subject EntityType names
                                                  --   (JSON list); NULL = any concrete
    subject_required BOOLEAN NOT NULL DEFAULT true,
    label            TEXT,                        -- display-friendly name; NULL → prettify `name`
    description      TEXT,
    parameters       JSON NOT NULL DEFAULT '{}',  -- {param: {type, required, ...}}
    inputs           JSON NOT NULL DEFAULT '{}',  -- {name: derived_from-style input}
    data_source      JSON NOT NULL,               -- {connection, execute} | {component, output}
    PRIMARY KEY (name)
)
"""

_DDL_RELATIONSHIP_TYPES = """
CREATE TABLE relationship_types (
    entity_type_name TEXT NOT NULL REFERENCES entity_types(name),
    name            TEXT NOT NULL,
    target_type     TEXT NOT NULL,          -- primary/first target; the JOIN key
                                            --   for single-target hydration
    target_types    JSON,                   -- full target list for a POLYMORPHIC
                                            --   relationship (NULL = monomorphic,
                                            --   i.e. just [target_type])
    cardinality     TEXT NOT NULL DEFAULT 'one',
    temporal        BOOLEAN NOT NULL DEFAULT true,
    inverse         TEXT,
    kind            TEXT,                   -- semantic class from the YAML
                                            --   declaration (e.g. 'network');
                                            --   NULL = ordinary relationship
    pose            BOOLEAN NOT NULL DEFAULT false, -- instances carry the target's
                                            --   pose in this entity's local frame
    description     TEXT,
    PRIMARY KEY (entity_type_name, name)
)
"""

_DDL_ENTITY_DATA_SOURCES = """
CREATE TABLE entity_data_sources (
    entity_type_name TEXT NOT NULL REFERENCES entity_types(name),
    section         TEXT NOT NULL DEFAULT 'primary',
    connection_name TEXT NOT NULL REFERENCES connections(name),
    source_table    TEXT NOT NULL,
    id_column       TEXT,
    id_prefix       TEXT,
    join_on         TEXT,
    column_mapping  JSON NOT NULL DEFAULT '{}',
    relationship_mapping JSON NOT NULL DEFAULT '{}',
    -- REST source binding (henosis_spec.md § REST source binding): the
    -- `data_source.rest` sub-block (collection / item / root / pagination).
    -- NULL for ATTACH-catalog (`table`) sources; source_table holds the
    -- collection path for a rest source.
    rest            JSON,
    -- Primary-section only: declares this table SCD2-versioned, enabling
    -- point-in-time (`at`) resolution. See models.py's EntityDataSource.
    valid_from_column TEXT,
    valid_to_column   TEXT,
    PRIMARY KEY (entity_type_name, section)
)
"""

_DDL_INDEXES = (
    "CREATE INDEX idx_entity_properties_type   ON entity_properties (entity_type_name, section)",
    "CREATE INDEX idx_relationship_types_type  ON relationship_types (entity_type_name)",
    "CREATE INDEX idx_entity_data_sources_conn ON entity_data_sources (connection_name)",
)

_DDL_SYNC_STATE = """
CREATE TABLE IF NOT EXISTS sync_state (
    entity_type_name TEXT NOT NULL,
    section         TEXT NOT NULL DEFAULT 'primary',
    last_sync_at    TIMESTAMPTZ,
    PRIMARY KEY (entity_type_name, section)
)
"""

_DDL_GRAPH_NODES = """
CREATE TABLE IF NOT EXISTS graph_nodes (
    entity_id   TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    PRIMARY KEY (entity_id)
)
"""

_DDL_GRAPH_EDGES = """
CREATE TABLE IF NOT EXISTS graph_edges (
    from_id      TEXT NOT NULL,
    relationship TEXT NOT NULL,
    to_id        TEXT NOT NULL,
    valid_from   TIMESTAMPTZ,
    valid_to     TIMESTAMPTZ,
    source_id    TEXT NOT NULL,
    PRIMARY KEY (from_id, relationship, to_id)
)
"""

_DDL_GRAPH_INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_edges_from ON graph_edges (from_id, relationship)",
    "CREATE INDEX IF NOT EXISTS idx_edges_to   ON graph_edges (to_id,   relationship)",
)

# Leaf-first for DROP, matching root-first CREATE order below in reverse.
_CHILD_TABLES = (
    "entity_data_sources",
    "entity_properties",
    "entity_spatial",
    "entity_lifecycle",
    "entity_documents",
    "actions",
    "relationship_types",
)
_ROOT_TABLES = ("entity_types", "connections", "project_settings")


def rebuild_ontology_schema(con: duckdb.DuckDBPyConnection) -> None:
    """Drops (leaf-first) and recreates (root-first) every ontology table.
    Issues no transaction control itself — the caller (compiler.py) wraps
    this, plus every insert, in one BEGIN/COMMIT/ROLLBACK. Never touches
    sync_state/graph_nodes/graph_edges — call ensure_sync_and_graph_tables
    separately for those (idempotent, safe every compile).
    """
    for table in _CHILD_TABLES:
        con.execute(f"DROP TABLE IF EXISTS {table}")
    for table in _ROOT_TABLES:
        con.execute(f"DROP TABLE IF EXISTS {table}")

    con.execute(_DDL_CONNECTIONS)
    con.execute(_DDL_PROJECT_SETTINGS)
    con.execute(_DDL_ENTITY_TYPES)
    con.execute(_DDL_ENTITY_PROPERTIES)
    con.execute(_DDL_ENTITY_SPATIAL)
    con.execute(_DDL_ENTITY_LIFECYCLE)
    con.execute(_DDL_ENTITY_DOCUMENTS)
    con.execute(_DDL_ACTIONS)
    con.execute(_DDL_RELATIONSHIP_TYPES)
    con.execute(_DDL_ENTITY_DATA_SOURCES)
    for ddl in _DDL_INDEXES:
        con.execute(ddl)


def ensure_sync_and_graph_tables(con: duckdb.DuckDBPyConnection) -> None:
    """CREATE ... IF NOT EXISTS for sync_state/graph_nodes/graph_edges +
    their indexes. Safe to call on every compile — verified empirically
    that DuckDB's CREATE INDEX IF NOT EXISTS is idempotent.
    """
    con.execute(_DDL_SYNC_STATE)
    con.execute(_DDL_GRAPH_NODES)
    con.execute(_DDL_GRAPH_EDGES)
    for ddl in _DDL_GRAPH_INDEXES:
        con.execute(ddl)


# ---------------------------------------------------------------------------
# Write side — one row dataclass + insert_* function per table
# ---------------------------------------------------------------------------


def _dumps(value: dict[str, Any] | list[Any] | None) -> str | None:
    return None if value is None else json.dumps(value)


@dataclass(frozen=True)
class ConnectionRow:
    name: str
    connection_type: str
    config: dict[str, Any]


def insert_connection(con: duckdb.DuckDBPyConnection, row: ConnectionRow) -> None:
    con.execute(
        "INSERT INTO connections (name, connection_type, config) VALUES (?, ?, ?)",
        [row.name, row.connection_type, _dumps(row.config)],
    )


@dataclass(frozen=True)
class ProjectSettingsRow:
    secrets_backend: str = "env"
    vault_address: str | None = None
    vault_token: str | None = None


def insert_project_settings(con: duckdb.DuckDBPyConnection, row: ProjectSettingsRow) -> None:
    con.execute(
        "INSERT INTO project_settings (secrets_backend, vault_address, vault_token) "
        "VALUES (?, ?, ?)",
        [row.secrets_backend, row.vault_address, row.vault_token],
    )


def get_project_settings(con: duckdb.DuckDBPyConnection) -> ProjectSettingsRow:
    row = con.execute(
        "SELECT secrets_backend, vault_address, vault_token FROM project_settings"
    ).fetchone()
    if row is None:
        return ProjectSettingsRow()
    return ProjectSettingsRow(secrets_backend=row[0], vault_address=row[1], vault_token=row[2])


@dataclass(frozen=True)
class EntityTypeRow:
    name: str
    extends: str | None
    abstract: bool
    description: str | None


def insert_entity_type(con: duckdb.DuckDBPyConnection, row: EntityTypeRow) -> None:
    con.execute(
        "INSERT INTO entity_types (name, extends, abstract, description) VALUES (?, ?, ?, ?)",
        [row.name, row.extends, row.abstract, row.description],
    )


@dataclass(frozen=True)
class EntityPropertyRow:
    entity_type_name: str
    section: Literal["identity", "state", "observations"]
    name: str
    value_type: str
    required: bool = False
    unique_prop: bool = False
    unit: str | None = None
    crs: str | None = None
    enum_values: list[str] | None = None
    range_min: float | None = None
    range_max: float | None = None
    derived_from: dict[str, Any] | None = None
    data_source: dict[str, Any] | None = None
    description: str | None = None


def insert_entity_property(con: duckdb.DuckDBPyConnection, row: EntityPropertyRow) -> None:
    con.execute(
        """
        INSERT INTO entity_properties
            (entity_type_name, section, name, value_type, required, unique_prop,
             unit, crs, enum_values, range_min, range_max, derived_from, data_source, description)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            row.entity_type_name,
            row.section,
            row.name,
            row.value_type,
            row.required,
            row.unique_prop,
            row.unit,
            row.crs,
            row.enum_values,
            row.range_min,
            row.range_max,
            _dumps(row.derived_from),
            _dumps(row.data_source),
            row.description,
        ],
    )


@dataclass(frozen=True)
class EntitySpatialRow:
    entity_type_name: str
    geometry: str
    frame: str = "geographic"
    crs: str | None = "EPSG:4326"
    frame_of: str | None = None


def insert_entity_spatial(con: duckdb.DuckDBPyConnection, row: EntitySpatialRow) -> None:
    con.execute(
        "INSERT INTO entity_spatial (entity_type_name, geometry, frame, crs, frame_of)"
        " VALUES (?, ?, ?, ?, ?)",
        [row.entity_type_name, row.geometry, row.frame, row.crs, row.frame_of],
    )


@dataclass(frozen=True)
class EntityLifecycleRow:
    entity_type_name: str
    tracked: bool
    states: list[str]


def insert_entity_lifecycle(con: duckdb.DuckDBPyConnection, row: EntityLifecycleRow) -> None:
    con.execute(
        "INSERT INTO entity_lifecycle (entity_type_name, tracked, states) VALUES (?, ?, ?)",
        [row.entity_type_name, row.tracked, row.states],
    )


@dataclass(frozen=True)
class EntityDocumentRow:
    entity_type_name: str
    name: str
    media_type: str
    cardinality: str = "one"
    data_source: dict[str, Any] | None = None


def insert_entity_document(con: duckdb.DuckDBPyConnection, row: EntityDocumentRow) -> None:
    con.execute(
        "INSERT INTO entity_documents "
        "(entity_type_name, name, media_type, cardinality, data_source) "
        "VALUES (?, ?, ?, ?, ?)",
        [
            row.entity_type_name,
            row.name,
            row.media_type,
            row.cardinality,
            None if row.data_source is None else _dumps(row.data_source),
        ],
    )


@dataclass(frozen=True)
class ActionRow:
    """One compiled action. `owner_type` is the declaring EntityType for an
    entity-scoped `actions:` entry (and NULL for a top-level `Action`).
    `subject_target` is the list of EntityType names the subject may be (None =
    any concrete type). An entity-scoped action desugars to
    owner_type=<type>, subject_target=[<type>], subject_required=true."""

    name: str
    data_source: dict[str, Any]
    owner_type: str | None = None
    subject_target: list[str] | None = None
    subject_required: bool = True
    parameters: dict[str, Any] | None = None
    inputs: dict[str, Any] | None = None
    description: str | None = None
    # Display-friendly name for UI action pickers; None → caller prettifies `name`.
    label: str | None = None


def insert_action(con: duckdb.DuckDBPyConnection, row: ActionRow) -> None:
    con.execute(
        "INSERT INTO actions "
        "(name, owner_type, subject_target, subject_required, description, "
        " parameters, inputs, data_source, label) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            row.name,
            row.owner_type,
            None if row.subject_target is None else _dumps(row.subject_target),
            row.subject_required,
            row.description,
            _dumps(row.parameters or {}),
            _dumps(row.inputs or {}),
            _dumps(row.data_source),
            row.label,
        ],
    )


@dataclass(frozen=True)
class RelationshipTypeRow:
    entity_type_name: str
    name: str
    target_type: str
    # Full target list for a polymorphic relationship; None = monomorphic
    # (targets() then falls back to [target_type]).
    target_types: tuple[str, ...] | None = None
    cardinality: str = "one"
    temporal: bool = True
    inverse: str | None = None
    kind: str | None = None
    pose: bool = False
    description: str | None = None

    @property
    def targets(self) -> tuple[str, ...]:
        """Target EntityType name(s), always non-empty (one for monomorphic)."""
        return self.target_types if self.target_types else (self.target_type,)

    @property
    def is_polymorphic(self) -> bool:
        return self.target_types is not None


def insert_relationship_type(con: duckdb.DuckDBPyConnection, row: RelationshipTypeRow) -> None:
    con.execute(
        """
        INSERT INTO relationship_types
            (entity_type_name, name, target_type, target_types, cardinality,
             temporal, inverse, kind, pose, description)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            row.entity_type_name,
            row.name,
            row.target_type,
            json.dumps(list(row.target_types)) if row.target_types else None,
            row.cardinality,
            row.temporal,
            row.inverse,
            row.kind,
            row.pose,
            row.description,
        ],
    )


@dataclass(frozen=True)
class EntityDataSourceRow:
    entity_type_name: str
    section: Literal["primary", "spatial", "state"]
    connection_name: str
    source_table: str
    id_column: str | None = None
    id_prefix: str | None = None
    join_on: str | None = None
    column_mapping: dict[str, Any] | None = None
    relationship_mapping: dict[str, Any] | None = None
    valid_from_column: str | None = None
    valid_to_column: str | None = None
    # REST source binding sub-block (None for ATTACH-catalog `table` sources).
    rest: dict[str, Any] | None = None


def insert_entity_data_source(con: duckdb.DuckDBPyConnection, row: EntityDataSourceRow) -> None:
    con.execute(
        """
        INSERT INTO entity_data_sources
            (entity_type_name, section, connection_name, source_table, id_column,
             id_prefix, join_on, column_mapping, relationship_mapping,
             valid_from_column, valid_to_column, rest)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            row.entity_type_name,
            row.section,
            row.connection_name,
            row.source_table,
            row.id_column,
            row.id_prefix,
            row.join_on,
            _dumps(row.column_mapping) if row.column_mapping is not None else "{}",
            _dumps(row.relationship_mapping) if row.relationship_mapping is not None else "{}",
            row.valid_from_column,
            row.valid_to_column,
            _dumps(row.rest),
        ],
    )


# ---------------------------------------------------------------------------
# Read side
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ConnectionInfo:
    name: str
    connection_type: str
    config: dict[str, Any]


def list_connections(con: duckdb.DuckDBPyConnection) -> list[ConnectionInfo]:
    rows = con.execute(
        "SELECT name, connection_type, config FROM connections ORDER BY name"
    ).fetchall()
    return [ConnectionInfo(name=r[0], connection_type=r[1], config=json.loads(r[2])) for r in rows]


def get_connection(con: duckdb.DuckDBPyConnection, name: str) -> ConnectionInfo | None:
    row = con.execute(
        "SELECT name, connection_type, config FROM connections WHERE name = ?", [name]
    ).fetchone()
    if row is None:
        return None
    return ConnectionInfo(name=row[0], connection_type=row[1], config=json.loads(row[2]))


@dataclass(frozen=True)
class PrimaryBinding:
    entity_type_name: str
    extends: str | None
    abstract: bool
    source_table: str
    id_column: str
    id_prefix: str
    column_mapping: dict[str, Any]
    relationship_mapping: dict[str, Any]
    connection_name: str
    connection_type: str
    config: dict[str, Any]
    valid_from_column: str | None = None
    valid_to_column: str | None = None
    # REST source binding sub-block (None for ATTACH-catalog `table` sources).
    # For a rest source, `source_table` holds the collection path.
    rest: dict[str, Any] | None = None


_RESOLVE_ENTITY_TYPE_SELECT = """
    SELECT
        et.name, et.extends, et.abstract,
        eds.source_table, eds.id_column, eds.id_prefix,
        eds.column_mapping, eds.relationship_mapping,
        c.name, c.connection_type, c.config,
        eds.valid_from_column, eds.valid_to_column, eds.rest
    FROM entity_types et
    JOIN entity_data_sources eds ON eds.entity_type_name = et.name AND eds.section = 'primary'
    JOIN connections c           ON c.name = eds.connection_name
"""


def _row_to_primary_binding(row: Any) -> PrimaryBinding:
    return PrimaryBinding(
        entity_type_name=row[0],
        extends=row[1],
        abstract=row[2],
        source_table=row[3],
        id_column=row[4],
        id_prefix=row[5],
        column_mapping=json.loads(row[6]),
        relationship_mapping=json.loads(row[7]),
        connection_name=row[8],
        connection_type=row[9],
        config=json.loads(row[10]),
        valid_from_column=row[11],
        valid_to_column=row[12],
        rest=json.loads(row[13]) if row[13] is not None else None,
    )


def resolve_entity_type(con: duckdb.DuckDBPyConnection, name: str) -> PrimaryBinding | None:
    row = con.execute(
        _RESOLVE_ENTITY_TYPE_SELECT + " WHERE et.name = ? LIMIT 1", [name]
    ).fetchone()
    return None if row is None else _row_to_primary_binding(row)


def list_rest_entity_bindings(
    con: duckdb.DuckDBPyConnection, connection_name: str
) -> list[dict[str, Any]]:
    """Every primary REST binding on `connection_name`, as the plain-dict
    `entity_bindings` a fallback connector's `ConnectorContext` carries
    (connectors/fallback_base.py). Lets `RestConnector.fetch` map a query onto
    the right endpoint without re-reading the ontology store at query time."""
    rows = con.execute(
        """
        SELECT entity_type_name, source_table, id_column, id_prefix, column_mapping, rest
        FROM entity_data_sources
        WHERE connection_name = ? AND section = 'primary' AND rest IS NOT NULL
        """,
        [connection_name],
    ).fetchall()
    return [
        {
            "entity_type": r[0],
            "source_table": r[1],
            "id_column": r[2],
            "id_prefix": r[3],
            "column_mapping": json.loads(r[4]),
            "rest": json.loads(r[5]),
        }
        for r in rows
    ]


def resolve_entity_type_by_id_prefix(
    con: duckdb.DuckDBPyConnection, entity_id: str
) -> PrimaryBinding | None:
    """Resolves an EntityType from an entity_id alone, by its id_prefix
    (everything up to and including the first ':'). Used by
    get_relationships, whose signature takes no `type` parameter. Assumes
    id_prefix is unique across EntityTypes — validator._check_unique_id_prefixes
    enforces this at compile time.
    """
    if ":" not in entity_id:
        return None
    prefix = entity_id.split(":", 1)[0] + ":"
    row = con.execute(
        _RESOLVE_ENTITY_TYPE_SELECT + " WHERE eds.id_prefix = ? LIMIT 1", [prefix]
    ).fetchone()
    return None if row is None else _row_to_primary_binding(row)


def entity_type_exists(con: duckdb.DuckDBPyConnection, name: str) -> bool:
    return con.execute("SELECT 1 FROM entity_types WHERE name = ?", [name]).fetchone() is not None


@dataclass(frozen=True)
class SectionOverride:
    section: str
    source_table: str
    join_on: str
    column_mapping: dict[str, Any]
    connection_name: str
    connection_type: str
    config: dict[str, Any]


def resolve_section_overrides(
    con: duckdb.DuckDBPyConnection, entity_type_name: str
) -> list[SectionOverride]:
    rows = con.execute(
        """
        SELECT eds.section, eds.source_table, eds.join_on, eds.column_mapping,
               c.name, c.connection_type, c.config
        FROM entity_data_sources eds
        JOIN connections c ON c.name = eds.connection_name
        WHERE eds.entity_type_name = ?
          AND eds.section != 'primary'
        """,
        [entity_type_name],
    ).fetchall()
    return [
        SectionOverride(
            section=r[0],
            source_table=r[1],
            join_on=r[2],
            column_mapping=json.loads(r[3]),
            connection_name=r[4],
            connection_type=r[5],
            config=json.loads(r[6]),
        )
        for r in rows
    ]


@dataclass(frozen=True)
class PropertyInfo:
    section: str
    name: str
    value_type: str
    unit: str | None
    crs: str | None
    enum_values: list[str] | None
    derived_from: dict[str, Any] | None
    data_source: dict[str, Any] | None
    description: str | None = None


_LIST_PROPERTIES_SELECT = """
    SELECT section, name, value_type, unit, crs, enum_values, derived_from, data_source,
           description
    FROM entity_properties
"""


def _row_to_property_info(r: Any) -> PropertyInfo:
    return PropertyInfo(
        section=r[0],
        name=r[1],
        value_type=r[2],
        unit=r[3],
        crs=r[4],
        enum_values=r[5],
        derived_from=json.loads(r[6]) if r[6] is not None else None,
        data_source=json.loads(r[7]) if r[7] is not None else None,
        description=r[8],
    )


def list_properties(con: duckdb.DuckDBPyConnection, entity_type_name: str) -> list[PropertyInfo]:
    rows = con.execute(
        _LIST_PROPERTIES_SELECT + " WHERE entity_type_name = ? ORDER BY section, name",
        [entity_type_name],
    ).fetchall()
    return [_row_to_property_info(r) for r in rows]


def get_property(
    con: duckdb.DuckDBPyConnection, entity_type_name: str, section: str, name: str
) -> PropertyInfo | None:
    row = con.execute(
        _LIST_PROPERTIES_SELECT + " WHERE entity_type_name = ? AND section = ? AND name = ?",
        [entity_type_name, section, name],
    ).fetchone()
    return None if row is None else _row_to_property_info(row)


@dataclass(frozen=True)
class RelationshipBinding:
    name: str
    target_type: str
    cardinality: str
    temporal: bool
    source_table: str
    id_column: str
    column_mapping: dict[str, Any]
    connection_name: str
    connection_type: str
    config: dict[str, Any]


def resolve_relationship(
    con: duckdb.DuckDBPyConnection, entity_type_name: str, rel_name: str
) -> RelationshipBinding | None:
    row = con.execute(
        """
        SELECT
            rt.name, rt.target_type, rt.cardinality, rt.temporal,
            eds.source_table, eds.id_column, eds.column_mapping,
            c.name, c.connection_type, c.config
        FROM relationship_types rt
        JOIN entity_data_sources eds ON eds.entity_type_name = rt.target_type
                                     AND eds.section = 'primary'
        JOIN connections c ON c.name = eds.connection_name
        WHERE rt.entity_type_name = ?
          AND rt.name = ?
        """,
        [entity_type_name, rel_name],
    ).fetchone()
    if row is None:
        return None
    return RelationshipBinding(
        name=row[0],
        target_type=row[1],
        cardinality=row[2],
        temporal=row[3],
        source_table=row[4],
        id_column=row[5],
        column_mapping=json.loads(row[6]),
        connection_name=row[7],
        connection_type=row[8],
        config=json.loads(row[9]),
    )


# ---------------------------------------------------------------------------
# Ontology introspection (list_types/get_type) — pure reads, no connectors.
# Reads whose shape matches a single table exactly reuse the write-side row
# dataclasses above directly.
# ---------------------------------------------------------------------------


def list_entity_types(con: duckdb.DuckDBPyConnection) -> list[EntityTypeRow]:
    rows = con.execute(
        "SELECT name, extends, abstract, description FROM entity_types ORDER BY name"
    ).fetchall()
    return [EntityTypeRow(name=r[0], extends=r[1], abstract=r[2], description=r[3]) for r in rows]


def get_entity_type(con: duckdb.DuckDBPyConnection, name: str) -> EntityTypeRow | None:
    row = con.execute(
        "SELECT name, extends, abstract, description FROM entity_types WHERE name = ?", [name]
    ).fetchone()
    if row is None:
        return None
    return EntityTypeRow(name=row[0], extends=row[1], abstract=row[2], description=row[3])


def get_entity_spatial(
    con: duckdb.DuckDBPyConnection, entity_type_name: str
) -> EntitySpatialRow | None:
    row = con.execute(
        "SELECT entity_type_name, geometry, frame, crs, frame_of"
        " FROM entity_spatial WHERE entity_type_name = ?",
        [entity_type_name],
    ).fetchone()
    if row is None:
        return None
    return EntitySpatialRow(
        entity_type_name=row[0], geometry=row[1], frame=row[2], crs=row[3], frame_of=row[4]
    )


def get_entity_lifecycle(
    con: duckdb.DuckDBPyConnection, entity_type_name: str
) -> EntityLifecycleRow | None:
    row = con.execute(
        "SELECT entity_type_name, tracked, states FROM entity_lifecycle WHERE entity_type_name = ?",
        [entity_type_name],
    ).fetchone()
    if row is None:
        return None
    return EntityLifecycleRow(entity_type_name=row[0], tracked=row[1], states=row[2])


def list_entity_documents(
    con: duckdb.DuckDBPyConnection, entity_type_name: str
) -> list[EntityDocumentRow]:
    rows = con.execute(
        "SELECT entity_type_name, name, media_type, cardinality, data_source "
        "FROM entity_documents WHERE entity_type_name = ? ORDER BY name",
        [entity_type_name],
    ).fetchall()
    return [
        EntityDocumentRow(
            entity_type_name=r[0],
            name=r[1],
            media_type=r[2],
            cardinality=r[3],
            data_source=None if r[4] is None else json.loads(r[4]),
        )
        for r in rows
    ]


def _action_row(r: tuple) -> ActionRow:
    return ActionRow(
        name=r[0],
        owner_type=r[1],
        subject_target=json.loads(r[2]) if r[2] is not None else None,
        subject_required=r[3],
        description=r[4],
        parameters=json.loads(r[5]) if r[5] is not None else {},
        inputs=json.loads(r[6]) if r[6] is not None else {},
        data_source=json.loads(r[7]),
        label=r[8],
    )


_ACTION_COLUMNS = (
    "name, owner_type, subject_target, subject_required, description, "
    "parameters, inputs, data_source, label"
)


def list_actions(con: duckdb.DuckDBPyConnection) -> list[ActionRow]:
    rows = con.execute(
        f"SELECT {_ACTION_COLUMNS} FROM actions ORDER BY name"
    ).fetchall()
    return [_action_row(r) for r in rows]


def get_action(con: duckdb.DuckDBPyConnection, name: str) -> ActionRow | None:
    row = con.execute(
        f"SELECT {_ACTION_COLUMNS} FROM actions WHERE name = ?", [name]
    ).fetchone()
    return None if row is None else _action_row(row)


_RELATIONSHIP_TYPE_COLUMNS = (
    "entity_type_name, name, target_type, target_types, cardinality, "
    "temporal, inverse, kind, pose, description"
)


def _relationship_type_row(r: tuple) -> RelationshipTypeRow:
    return RelationshipTypeRow(
        entity_type_name=r[0],
        name=r[1],
        target_type=r[2],
        target_types=tuple(json.loads(r[3])) if r[3] is not None else None,
        cardinality=r[4],
        temporal=r[5],
        inverse=r[6],
        kind=r[7],
        pose=r[8],
        description=r[9],
    )


def list_relationship_types(
    con: duckdb.DuckDBPyConnection, entity_type_name: str
) -> list[RelationshipTypeRow]:
    rows = con.execute(
        f"SELECT {_RELATIONSHIP_TYPE_COLUMNS} "
        "FROM relationship_types WHERE entity_type_name = ? ORDER BY name",
        [entity_type_name],
    ).fetchall()
    return [_relationship_type_row(r) for r in rows]


def resolve_inverse_relationship(
    con: duckdb.DuckDBPyConnection, target_entity_type_name: str, inverse_name: str
) -> RelationshipTypeRow | None:
    """Finds the *other* EntityType's relationship declaring
    `inverse: <inverse_name>` with `target: <target_entity_type_name>` —
    the query-time counterpart to validator.py's
    `_check_derived_from_inverse_refs`, which builds this same
    `(target_type, inverse)` index in-memory at compile time. Used by
    `derived_from` Form B: the caller resolves the returned row's
    `entity_type_name` via `resolve_entity_type` to get the source type's
    full `PrimaryBinding` (FK column/id_prefix via `.relationship_mapping`,
    or `via_table` — unresolvable without the graph store).
    """
    # Match monomorphic (target_type) or polymorphic (target appears in the
    # target_types list) relationships whose declared inverse points back here.
    row = con.execute(
        f"SELECT {_RELATIONSHIP_TYPE_COLUMNS} FROM relationship_types "
        "WHERE inverse = ? AND (target_type = ? OR json_contains(target_types, ?)) LIMIT 1",
        [inverse_name, target_entity_type_name, json.dumps(target_entity_type_name)],
    ).fetchone()
    if row is None:
        return None
    return _relationship_type_row(row)


@dataclass(frozen=True)
class SyncableBinding:
    """A primary binding with a non-empty relationship_mapping — a
    candidate for `henosis sync` to pull edges from.
    """

    entity_type_name: str
    source_table: str
    relationship_mapping: dict[str, Any]
    last_sync_at: datetime | None
    connection_name: str
    connection_type: str
    config: dict[str, Any]


def list_syncable_bindings(con: duckdb.DuckDBPyConnection) -> list[SyncableBinding]:
    rows = con.execute(
        """
        SELECT
            eds.entity_type_name, eds.source_table, eds.relationship_mapping,
            ss.last_sync_at, c.name, c.connection_type, c.config
        FROM entity_data_sources eds
        JOIN connections c ON c.name = eds.connection_name
        LEFT JOIN sync_state ss ON ss.entity_type_name = eds.entity_type_name
                                AND ss.section = eds.section
        WHERE eds.section = 'primary'
          AND eds.relationship_mapping != '{}'::JSON
        ORDER BY eds.entity_type_name
        """
    ).fetchall()
    return [
        SyncableBinding(
            entity_type_name=r[0],
            source_table=r[1],
            relationship_mapping=json.loads(r[2]),
            last_sync_at=r[3],
            connection_name=r[4],
            connection_type=r[5],
            config=json.loads(r[6]),
        )
        for r in rows
    ]


def get_sync_watermark(
    con: duckdb.DuckDBPyConnection, entity_type_name: str, section: str = "primary"
) -> datetime | None:
    row = con.execute(
        "SELECT last_sync_at FROM sync_state WHERE entity_type_name = ? AND section = ?",
        [entity_type_name, section],
    ).fetchone()
    return row[0] if row else None


def update_sync_watermark(
    con: duckdb.DuckDBPyConnection, entity_type_name: str, section: str = "primary"
) -> None:
    con.execute(
        """
        INSERT INTO sync_state (entity_type_name, section, last_sync_at)
        VALUES (?, ?, now())
        ON CONFLICT (entity_type_name, section) DO UPDATE SET last_sync_at = excluded.last_sync_at
        """,
        [entity_type_name, section],
    )
