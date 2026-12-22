"""HenosisEngine: the single interface used by every caller (MCP server,
REST API, CLI, explorer). Orchestrates ontology/store.py lookups,
engine/planner.py SQL generation, the one place that calls `.execute()`
(wrapping duckdb.Error into ConnectorError), and engine/mapper.py
row->Entity mapping.
"""

from __future__ import annotations

import dataclasses
import json
import operator
import re
import time
import uuid
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, NamedTuple, cast

import duckdb

from henosis.connectors import documents as documents_reader
from henosis.connectors import duckdb_ext, registry
from henosis.connectors.attach_base import FileGlobAttachedConnection, sql_literal
from henosis.connectors.duckdb_ext import AttachedConnection
from henosis.connectors.fallback_base import FetchRequest, ViewAttachedConnection
from henosis.engine import action_log, geo, mapper, planner, session
from henosis.engine.types import (
    ActionInfo,
    ActionNotSupported,
    ActionParameterError,
    ActionParameterInfo,
    ActionResult,
    AmbiguousReference,
    ConnectionNotFound,
    ConnectionSummary,
    ConnectionTestResult,
    ConnectorError,
    DocumentNotFound,
    DocumentResult,
    Entity,
    EntityFilters,
    EntityGroup,
    EntityHistoryResult,
    EntityList,
    EntityNotFound,
    EntityTypeDetail,
    EntityTypeSummary,
    FacetValue,
    FacetValuesResult,
    FieldNotFound,
    FieldNotSupported,
    GraphNode,
    HenosisError,
    ImpactNode,
    ImpactTotal,
    NetworkGraph,
    NetworkImpact,
    NetworkTrace,
    NoDataAvailable,
    Observation,
    ObservationResult,
    PropertyDetail,
    RelatedEntity,
    RelationshipDetail,
    RelationshipResult,
    TemporalError,
    TracedEdge,
    TracedNode,
    TraversalError,
    TypeNotFound,
    options_hint,
)
from henosis.ontology import store
from henosis.ontology.loader import LoaderError, load_project_manifest
from henosis.ontology.models import Project
from henosis.ontology.store import PrimaryBinding
from henosis.security.credentials import get_backend_for_name
from henosis.streaming.hub import STREAM_TYPES, StreamHub, expand_topic, hub_for, topic_pattern

_RANGE_COMPARATORS: dict[str, Callable[[Any, Any], bool]] = {
    "gte": operator.ge,
    "lte": operator.le,
    "gt": operator.gt,
    "lt": operator.lt,
}

_ACTION_PLACEHOLDER_RE = re.compile(r"\{([a-z_][a-z0-9_]*)\}")


def _naive_utc(t: datetime) -> datetime:
    return t.astimezone(UTC).replace(tzinfo=None) if t.tzinfo else t


def _cast_stream(value: Any, value_type: str) -> Any:
    """A streamed reading (often text off the wire) as the property's declared type."""
    if value is None:
        return None
    try:
        if value_type == "float":
            return float(value)
        if value_type == "integer":
            return int(float(value))
        if value_type == "boolean":
            return (
                value
                if isinstance(value, bool)
                else str(value).lower() in ("1", "true", "yes", "on")
            )
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, str) else json.dumps(value)


_MISSING = object()


def _pick(value: Any, field: str | None) -> Any:
    """The `field` of a message carrying several observations (a JSON object), or the message
    itself when the binding has no field; `_MISSING` when the message lacks the field."""
    if field is None:
        return value
    if isinstance(value, str | bytes):
        try:
            value = json.loads(value)
        except ValueError:
            return _MISSING
    return value.get(field, _MISSING) if isinstance(value, dict) else _MISSING


def latest_stream_reading(
    hub: StreamHub, connection: str, topic: str, field: str | None
) -> tuple[datetime, Any] | None:
    """The newest reading on a topic that carries `field` (any reading when there's no field)."""
    reading = hub.latest(connection, topic)
    if reading is None or _pick(reading[1], field) is not _MISSING:
        return None if reading is None else (reading[0], _pick(reading[1], field))
    now = datetime.now(UTC)
    rows = _stream_rows(hub.window(connection, topic, now - hub.retain(connection), now), field)
    return rows[-1] if rows else None


def _stream_rows(rows: list[tuple[datetime, Any]], field: str | None) -> list[tuple[datetime, Any]]:
    picked = [(t, _pick(v, field)) for t, v in rows]
    return [(t, v) for t, v in picked if v is not _MISSING]


@dataclasses.dataclass(frozen=True)
class StreamBinding:
    property: str
    value_type: str
    connection: str
    pattern: re.Pattern[str]
    id_prefix: str
    field: str | None = None

    def value(self, raw: Any) -> Any:
        """This binding's typed value from a message, or `_MISSING` when it isn't in it."""
        v = _pick(raw, self.field)
        return v if v is _MISSING else _cast_stream(v, self.value_type)

    def entity_id(self, topic: str) -> str | None:
        m = self.pattern.match(topic)
        if m is None:
            return None
        found = m.groupdict()
        if found.get("entity_id"):
            return found["entity_id"]
        return f"{self.id_prefix}{found['raw_id']}" if found.get("raw_id") else None


class FileWatch(NamedTuple):
    """One file-backed observation of a type: each entity's Parquet file, and its columns."""

    property: str
    value_type: str
    ts_col: str
    val_col: str
    files: dict[str, str]  # path -> entity id


class _ObsSource(NamedTuple):
    """A resolved observation binding as the SQL query builders consume it: a
    from-clause (table/view), an optional entity-scoping WHERE, and the
    timestamp/value column names. Uniform across parquet/table/tag sources."""

    from_clause: str
    where_sql: str
    where_params: list[Any]
    ts_col: str
    val_col: str


def _action_param_literal(name: str, value: Any, declared_type: str) -> str:
    """One action parameter value -> a DuckDB SQL literal, type-checked
    against its declaration. Booleans are rejected where an int/float is
    expected (Python's bool-is-int trap)."""
    if declared_type == "string":
        return sql_literal(str(value))
    if declared_type == "boolean":
        if not isinstance(value, bool):
            raise ActionParameterError(f"action parameter {name!r} expects a boolean")
        return "TRUE" if value else "FALSE"
    if declared_type == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ActionParameterError(f"action parameter {name!r} expects an integer")
        return str(value)
    if declared_type == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ActionParameterError(f"action parameter {name!r} expects a number")
        return repr(float(value))
    raise ActionParameterError(f"action parameter {name!r} has unknown type {declared_type!r}")


def _aggregate_scalar_values(values: list[Any], agg: str) -> Any:
    """Combine per-target observation values from a traverse input. count is
    the number of targets with data; the rest are ordinary reductions (for a
    cardinality-one hop, sum/avg/min/max all return the single value)."""
    if agg == "count":
        return len(values)
    if agg == "sum":
        return sum(values)
    if agg == "avg":
        return sum(values) / len(values)
    if agg == "min":
        return min(values)
    if agg == "max":
        return max(values)
    raise ActionParameterError(f"unsupported traverse-input agg {agg!r}")


def _scalar_sql_literal(value: Any) -> str:
    """An engine-resolved input value (an observation/relationship aggregate)
    -> a DuckDB SQL literal. Unlike `_action_param_literal`, the type is
    inferred from the resolved value rather than a declaration."""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    return sql_literal(str(value))


def _changed_row_count(cur: duckdb.DuckDBPyConnection) -> int | None:
    """DuckDB reports a DML changed-row count as a single-int result row; a
    remote `_execute` pass-through (`CALL postgres_execute(...)`) returns no
    such count. Degrade to None rather than fail either way."""
    try:
        row = cur.fetchone()
    except duckdb.Error:
        return None
    if row is not None and len(row) == 1 and isinstance(row[0], int):
        return row[0]
    return None


def _substitute_action_placeholders(template: str, bindings: dict[str, str]) -> str:
    def repl(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in bindings:
            raise ActionParameterError(
                f"action statement references {{{key}}}, which has no bound value "
                f"(unknown parameter, or an optional one that was not supplied)"
            )
        return bindings[key]

    return _ACTION_PLACEHOLDER_RE.sub(repl, template)


def _action_info(row: store.ActionRow) -> ActionInfo:
    """Project a compiled ActionRow into the caller-facing ActionInfo, keeping
    parameters in declaration order and dropping the routing binding."""
    params = row.parameters or {}
    return ActionInfo(
        name=row.name,
        owner_type=row.owner_type,
        subject_target=row.subject_target,
        subject_required=row.subject_required,
        label=row.label,
        form="python" if "component" in row.data_source else "execute",
        parameters=[
            ActionParameterInfo(
                name=pname,
                type=spec.get("type", "string"),
                required=spec.get("required", False),
                description=spec.get("description"),
            )
            for pname, spec in params.items()
        ],
        description=row.description,
        approval=row.approval,
    )


# Names of tables, columns and paths only: never connection config or credentials.
_SOURCE_KEYS = frozenset(
    {
        "connection",
        "table",
        "path_template",
        "column",
        "expr",
        "via_table",
        "entity_id_column",
        "timestamp_column",
        "value_column",
        "source_column",
        "target_column",
        "valid_from_column",
        "valid_to_column",
    }
)


def _source_fields(mapping: Any) -> dict[str, Any]:
    if isinstance(mapping, str):
        return {"column": mapping}
    if not isinstance(mapping, dict):
        return {}
    return {k: v for k, v in mapping.items() if k in _SOURCE_KEYS and isinstance(v, str)}


def _property_detail(p: store.PropertyInfo) -> PropertyDetail:
    return PropertyDetail(
        name=p.name,
        section=p.section,
        value_type=p.value_type,
        unit=p.unit,
        crs=p.crs,
        enum_values=p.enum_values,
        derived=p.derived_from is not None,
        derived_from=p.derived_from,
        description=p.description,
        unique=p.unique,
        streamed="topic_template" in (p.data_source or {}),
    )


def _parse_pose(raw: Any) -> dict[str, Any] | None:
    """A pose_column value → pose dict, or None when absent/malformed —
    a bad source row degrades to "no pose", never a 500 for the whole
    relationship result."""
    if raw is None:
        return None
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _entity_matches_filters(entity: Entity, filters: EntityFilters | None) -> bool:
    """Post-fetch filter for get_relationships' related entities — applied
    in Python against the already-fetched target Entity rather than pushed
    into SQL, since the target is fetched one at a time via get_entity
    regardless. Same filter shape as build_where_clause (bare scalar =
    exact match, {"gte"/"lte"/"gt"/"lt": v} = range).
    """
    if filters is None or not filters.properties:
        return True
    buckets = {"identity": entity.identity, "state": entity.state, "spatial": entity.spatial or {}}
    for path, expected in filters.properties.items():
        section, _, name = path.partition(".")
        bucket = buckets.get(section)
        if bucket is None or name not in bucket:
            return False
        actual = bucket[name]
        if isinstance(expected, list):
            if actual not in expected:
                return False
        elif isinstance(expected, dict):
            for op_key, op_value in expected.items():
                if op_key == "in":
                    if actual not in op_value:
                        return False
                elif op_key in _RANGE_COMPARATORS:
                    if not _RANGE_COMPARATORS[op_key](actual, op_value):
                        return False
                else:
                    raise ValueError(
                        f"unknown filter operator {op_key!r} for filter {path!r} "
                        f"(expected one of {sorted(_RANGE_COMPARATORS)} or 'in')"
                    )
        elif actual != expected:
            return False
    return True


_FORM_B_TTL_S = 2.0
_UNTIL_TTL_S = 60.0


_FAILED = object()  # a derived input that raised for one entity: its value is None


def _window_stats(values: Iterable[Any]) -> dict[str, float] | None:
    """avg/min/max/sum/count of the numeric values, or None when there are none."""
    xs = [float(v) for v in values if isinstance(v, (int, float, bool))]
    if not xs:
        return None
    return {
        "avg": sum(xs) / len(xs),
        "min": min(xs),
        "max": max(xs),
        "sum": sum(xs),
        "count": float(len(xs)),
    }


_LEADING_ZEROS = re.compile(r"\b0+(\d)")


def _norm_name(value: str) -> str:
    return re.sub(r"\s+", " ", _LEADING_ZEROS.sub(r"\1", value.strip().lower()))


def _exact(entity: Entity, want: str) -> bool:
    return (
        any(isinstance(v, str) and _norm_name(v) == want for v in entity.identity.values())
        or _norm_name(entity.id) == want
    )


class HenosisEngine:
    def __init__(self, project_dir: Path, *, read_only: bool = True) -> None:
        self._project_dir = Path(project_dir)
        self._session = session.open_session(project_dir, read_only=read_only)
        self._log: action_log.ActionLog | None = None
        self._form_b_cache: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
        self._until_cache: dict[str, tuple[float, dict[str, str]]] = {}

    def close(self) -> None:
        self._session.close()

    def get_project(self) -> Project:
        """The identity of the project this engine is serving, read from the
        parsed `henosis.yaml` manifest (name, version, optional description).
        A pure read of already-declared manifest state — no entity/observation
        data, no new query capability. Surfaced over REST by the
        project-identity route so the Canvas can scope its state per
        project."""
        doc = load_project_manifest(Path(self._session.project_dir))
        if not isinstance(doc.document, Project):
            raise LoaderError("project manifest did not parse to a Project")
        return doc.document

    def __enter__(self) -> HenosisEngine:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def _resolve_attached(self, binding: PrimaryBinding) -> AttachedConnection:
        return self._resolve_attached_by_name(binding.connection_name)

    def _resolve_attached_by_name(self, connection_name: str) -> AttachedConnection:
        attached = self._session.attached.get(connection_name)
        if attached is None:
            raise ConnectorError(f"connection {connection_name!r} is not attached")
        return attached

    def _ensure_fallback_view(
        self,
        binding: PrimaryBinding,
        attached: AttachedConnection,
        *,
        ids: list[str] | None = None,
    ) -> None:
        """For a Python-fallback source (REST), fetch rows now and register them
        as the session-scoped in-memory view the planner's `from_clause` reads;
        nothing is persisted. A no-op for ATTACH-catalog sources, whose
        `from_clause` addresses a live `alias.table`.
        """
        if not isinstance(attached, ViewAttachedConnection) or attached.connector is None:
            return
        batch = attached.connector.fetch(
            FetchRequest(entity_type=binding.entity_type_name, ids=ids)
        )
        attached.register(self._session.con, binding.source_table, batch)

    def _execute(
        self, sql: str, params: Sequence[Any], connection_name: str
    ) -> duckdb.DuckDBPyConnection:
        try:
            return self._session.con.execute(sql, list(params))
        except duckdb.Error as e:
            message = self._explain_query_error(e, connection_name)
            error_cls = NoDataAvailable if message == "No Data Available" else ConnectorError
            raise error_cls(message, cause=e) from e

    @staticmethod
    def _explain_query_error(e: duckdb.Error, connection_name: str) -> str:
        """A user-facing one-liner for a failed query. DuckDB echoes the
        offending SQL back as a `\\nLINE N: …^` trailer — pure noise in a
        widget's inline error — so we drop it (the raw error is kept on
        ConnectorError.cause for server-side logs). A parquet-backed source
        with no file for the requested key isn't an infrastructure fault:
        the entity simply has no recorded data, so we say exactly that."""
        detail = re.split(r"\n\s*LINE \d+:", str(e), maxsplit=1)[0].strip()
        if "IO Error" in detail and "No files found" in detail:
            return "No Data Available"
        return f"query failed against connection {connection_name!r}: {detail}"

    def _require_binding(self, type_name: str) -> PrimaryBinding:
        con = self._session.con
        if not store.entity_type_exists(con, type_name):
            raise TypeNotFound(
                f"no such EntityType: {type_name!r}"
                + options_hint(
                    type_name,
                    (r.name for r in store.list_entity_types(con)),
                    label="EntityTypes",
                )
            )
        binding = store.resolve_entity_type(con, type_name)
        if binding is None:
            raise EntityNotFound(
                f"{type_name!r} has no data_source — its schema and relationships are still "
                f"available via get_type, but no data can be fetched"
            )
        return binding

    def get_entity(
        self,
        type: str,
        id: str,
        fields: list[str] | None = None,
        at: datetime | None = None,
    ) -> Entity:
        con = self._session.con
        binding = self._require_binding(type)
        attached = self._resolve_attached(binding)
        self._ensure_fallback_view(binding, attached, ids=[planner.strip_id_prefix(binding, id)])
        fields, located_by = self._split_location(type, fields)
        projection = planner.resolve_projection(con, binding, fields, include_derived_state=True)
        sourced_projection = [p for p in projection if p in binding.column_mapping]
        derived_names = [p.split(".", 1)[1] for p in projection if p not in binding.column_mapping]

        sql, params = planner.build_get_entity_query(binding, attached, sourced_projection, id, at)
        cur = self._execute(sql, params, binding.connection_name)
        columns = [d[0] for d in cur.description]
        row = cur.fetchone()
        if row is None:
            suffix = f" at {at}" if at is not None else ""
            raise EntityNotFound(f"no {type!r} entity with id {id!r}{suffix}")
        entity = mapper.row_to_entity(binding, columns, row)

        for name in derived_names:
            entity.state[name] = self._evaluate_derived_state(binding, id, name)
        return self._with_location([entity], located_by)[0]

    def get_entities(
        self, type: str, ids: Sequence[str], fields: list[str] | None = None
    ) -> dict[str, Entity]:
        """Many entities of one type by id, keyed by id; missing ids are left out. One read per
        500 ids for sourced fields, and one batched evaluation per derived field."""
        con = self._session.con
        binding = self._require_binding(type)
        located_fields, located_by = self._split_location(type, fields)
        projection = planner.resolve_projection(
            con, binding, located_fields, include_derived_state=True
        )
        derived_names = [p.split(".", 1)[1] for p in projection if p not in binding.column_mapping]
        projection = [p for p in projection if p in binding.column_mapping]
        attached = self._resolve_attached(binding)
        out: dict[str, Entity] = {}
        unique = list(dict.fromkeys(ids))
        for start in range(0, len(unique), 500):
            chunk = unique[start : start + 500]
            self._ensure_fallback_view(
                binding, attached, ids=[planner.strip_id_prefix(binding, i) for i in chunk]
            )
            sql, params = planner.build_get_entities_query(binding, attached, projection, chunk)
            cur = self._execute(sql, params, binding.connection_name)
            columns = [d[0] for d in cur.description]
            entities = mapper.rows_to_entities(binding, columns, cur.fetchall())
            out.update((e.id, e) for e in self._with_location(entities, located_by))
        for name in derived_names:
            for eid, value in self._evaluate_derived_states(binding, list(out), name).items():
                out[eid].state[name] = value
        return out

    def _observed_location(self, type: str) -> str | None:
        """The geometry observation a moving type's location is read from, if any."""
        row = store.get_entity_spatial(self._session.con, type)
        return row.from_observation if row is not None and row.frame == "geographic" else None

    def _split_location(
        self, type: str, fields: list[str] | None
    ) -> tuple[list[str] | None, str | None]:
        """`fields` without an observed location, and the observation to fill it from when asked."""
        obs = self._observed_location(type)
        if obs is None or fields is None:
            return fields, None
        wants = any(f in ("*", "spatial.*", "spatial.geometry") for f in fields)
        rest = [f for f in fields if f not in ("spatial.*", "spatial.geometry")]
        return (rest or None), (obs if wants else None)

    def _with_location(self, entities: list[Entity], obs: str | None) -> list[Entity]:
        """Entities with their location set from the latest reading of `obs`."""
        if obs is None or not entities:
            return entities
        latest = self.get_latest_observations([e.id for e in entities], obs)
        out = []
        for e in entities:
            reading = latest.get(e.id)
            if reading is None or reading.value is None:
                out.append(e)
            else:
                out.append(
                    dataclasses.replace(e, spatial={**(e.spatial or {}), "geometry": reading.value})
                )
        return out

    def is_geographic(self, type: str) -> bool:
        """Whether a type's geometry is in world lon/lat (not a local frame on an asset)."""
        row = store.get_entity_spatial(self._session.con, type)
        return row is not None and row.frame == "geographic"

    def get_geometry(self, entity_id: str) -> dict[str, Any]:
        """An entity's geographic geometry as parsed GeoJSON, resolved from its id alone."""
        binding = store.resolve_entity_type_by_id_prefix(self._session.con, entity_id)
        if binding is None:
            raise TypeNotFound(f"no EntityType's id_prefix matches {entity_id!r}")
        type_name = binding.entity_type_name
        located = "spatial.geometry" in binding.column_mapping or self._observed_location(type_name)
        if not self.is_geographic(type_name) or not located:
            raise FieldNotSupported(f"{type_name!r} has no geographic location")
        entity = self.get_entity(type_name, entity_id, fields=["spatial.geometry"])
        geom = geo.parse((entity.spatial or {}).get("geometry"))
        if geom is None:
            raise EntityNotFound(f"{entity_id!r} has no location")
        return geom

    @staticmethod
    def _resolve_sort_path(binding: PrimaryBinding, name: str) -> str | None:
        """Map an order/group field reference to a bare *sourced column* field
        path, or None when it isn't one (an `expr:` column or absent). `name` is
        either a full path (`identity.account_balance`) or a bare leaf
        (`account_balance`, resolved against identity then state). Only a bare
        column can be pushed as ORDER BY / GROUP BY into the source; an expr
        column (DuckDB SQL) can't, so it returns None and the caller falls back."""
        candidates = [name] if "." in name else [f"identity.{name}", f"state.{name}"]
        for path in candidates:
            if isinstance(binding.column_mapping.get(path), str):
                return path
        return None

    def list_entities(
        self,
        type: str,
        filters: EntityFilters | None = None,
        fields: list[str] | None = None,
        at: datetime | None = None,
        limit: int = 50,
        offset: int = 0,
        order_by: str | None = None,
        descending: bool = False,
    ) -> EntityList:
        con = self._session.con
        if not store.entity_type_exists(con, type):
            raise TypeNotFound(f"no such EntityType: {type!r}")
        binding = store.resolve_entity_type(con, type)
        if binding is None:
            return EntityList(items=[], total=0, limit=limit, offset=offset)

        attached = self._resolve_attached(binding)
        self._ensure_fallback_view(binding, attached)
        order_path = None
        if order_by is not None:
            order_path = self._resolve_sort_path(binding, order_by)
            if order_path is None:
                raise FieldNotSupported(
                    f"order_by {order_by!r} is not a sourced, orderable field on {type!r}"
                    " (only a bare source column can be ordered server-side)"
                )
        fields, located_by = self._split_location(type, fields)
        projection = planner.resolve_projection(con, binding, fields)
        sql, params = planner.build_list_entities_query(
            binding, attached, projection, filters, at, limit, offset, order_path, descending
        )
        count_sql, count_params = planner.build_count_query(binding, attached, filters, at)

        cur = self._execute(sql, params, binding.connection_name)
        columns = [d[0] for d in cur.description]
        rows = cur.fetchall()
        total_row = self._execute(count_sql, count_params, binding.connection_name).fetchone()
        assert total_row is not None

        items = self._with_location(mapper.rows_to_entities(binding, columns, rows), located_by)
        return EntityList(items=items, total=total_row[0], limit=limit, offset=offset)

    def count_entities(
        self,
        type: str,
        filters: EntityFilters | None = None,
        at: datetime | None = None,
    ) -> int:
        con = self._session.con
        if not store.entity_type_exists(con, type):
            raise TypeNotFound(f"no such EntityType: {type!r}")
        binding = store.resolve_entity_type(con, type)
        if binding is None:
            return 0
        attached = self._resolve_attached(binding)
        self._ensure_fallback_view(binding, attached)
        sql, params = planner.build_count_query(binding, attached, filters, at)
        row = self._execute(sql, params, binding.connection_name).fetchone()
        assert row is not None
        return row[0]

    def count_by(
        self,
        type: str,
        field: str,
        filters: EntityFilters | None = None,
        at: datetime | None = None,
        limit: int = 1000,
    ) -> list[tuple[Any, int]]:
        """`(group value, count)` for one sourced field, most common first — the
        server-side GROUP BY that selection.aggregate_entities uses for its pushed
        count roll-up (a "N per <field>" answer without streaming rows to Python).
        `field` is a bare source column path or leaf; raises FieldNotSupported for
        anything else (an expr column can't be grouped server-side)."""
        binding = self._require_binding(type)
        field_path = self._resolve_sort_path(binding, field)
        if field_path is None:
            raise FieldNotSupported(
                f"group field {field!r} is not a sourced, groupable field on {type!r}"
                " (only a bare source column can be grouped server-side)"
            )
        attached = self._resolve_attached(binding)
        self._ensure_fallback_view(binding, attached)
        sql, params = planner.build_group_count_query(
            binding, attached, field_path, filters, at, limit
        )
        rows = self._execute(sql, params, binding.connection_name).fetchall()
        return [(r[0], r[1]) for r in rows]

    def search_entities(
        self,
        query: str,
        types: list[str] | None = None,
        fields: list[str] | None = None,
        limit: int = 20,
    ) -> EntityList:
        """Find entities by a free-text name/label match: case-insensitive
        substring (ILIKE) over every sourced *string* identity property
        (name, code, uwi, …), across all EntityTypes or a given `types`
        subset. v1 is text-only — spatial/property `filters` combination is
        not yet supported. Returns entity stubs (identity/state fields),
        current rows only (SCD2 `valid_to IS NULL`). `fields` is honoured
        only when exactly one type is searched, since a cross-type search
        can't project a field that isn't on every matched type.
        """
        con = self._session.con
        if types is not None:
            for t in types:
                if not store.entity_type_exists(con, t):
                    raise TypeNotFound(f"no such EntityType: {t!r}")
            type_names = types
        else:
            type_names = [t.name for t in store.list_entity_types(con)]

        items: list[Entity] = []
        for type_name in type_names:
            if len(items) >= limit:
                break
            binding = store.resolve_entity_type(con, type_name)
            if binding is None:
                continue
            search_paths = [
                f"identity.{p.name}"
                for p in store.list_properties(con, type_name)
                if p.section == "identity"
                and p.value_type == "string"
                and f"identity.{p.name}" in binding.column_mapping
            ]
            if not search_paths:
                continue
            attached = self._resolve_attached(binding)
            scoped, located_by = self._split_location(
                type_name, fields if types is not None and len(types) == 1 else None
            )
            projection = planner.resolve_projection(con, binding, scoped)
            sql, params = planner.build_search_query(
                binding, attached, projection, search_paths, query, None, limit
            )
            cur = self._execute(sql, params, binding.connection_name)
            columns = [d[0] for d in cur.description]
            items.extend(
                self._with_location(
                    mapper.rows_to_entities(binding, columns, cur.fetchall()), located_by
                )
            )

        items = items[:limit]
        return EntityList(items=items, total=len(items), limit=limit, offset=0)

    def resolve_ref(self, ref: str, type: str | None = None) -> str:
        """An entity id from an id or a name/code ("Arlen 012", "WO-2002").
        Names match exactly, ignoring case and leading zeros in numbers; a name
        matching several entities raises AmbiguousReference listing them."""
        con = self._session.con
        if ":" in ref and store.resolve_entity_type_by_id_prefix(con, ref) is not None:
            return ref
        types = [type] if type else None
        want = _norm_name(ref)
        candidates = list(self.search_entities(ref, types=types, limit=50).items)
        if not any(_exact(e, want) for e in candidates):
            words = re.findall(r"[A-Za-z]{3,}", ref)
            if words:
                more = self.search_entities(max(words, key=len), types=types, limit=5000)
                candidates += more.items
        exact = list({e.id: e for e in candidates if _exact(e, want)}.values())
        if len(exact) == 1:
            return exact[0].id
        if exact:
            listed = ", ".join(f"{e.id} ({e.type})" for e in exact[:8])
            raise AmbiguousReference(f"{ref!r} matches several entities: {listed}")
        near = ", ".join(
            f"{e.identity.get('name') or e.id} ({e.id})"
            for e in list({e.id: e for e in candidates}.values())[:5]
        )
        hint = f" — did you mean: {near}" if near else ""
        raise EntityNotFound(f"no entity named {ref!r}{hint}")

    def cel_names(self) -> tuple[dict[str, str | None], set[str]]:
        """Field name -> section ('identity'/'state', None when it differs by type),
        and every relationship name. Lets expressions say entity.name or entity.field."""
        cached = getattr(self, "_cel_names_cache", None)
        if cached is not None:
            return cast(tuple[dict[str, str | None], set[str]], cached)
        con = self._session.con
        sections: dict[str, str | None] = {}
        rels: set[str] = set()
        for t in store.list_entity_types(con):
            for p in store.list_properties(con, t.name):
                if p.section in ("identity", "state"):
                    prev = sections.get(p.name, p.section)
                    sections[p.name] = p.section if prev == p.section else None
            rels.update(r.name for r in store.list_relationship_types(con, t.name))
        self._cel_names_cache = (sections, rels)
        return sections, rels

    def select(
        self,
        expression: str,
        types: list[str] | None = None,
        limit: int = 1000,
        project: dict[str, str] | None = None,
        order_by: str | None = None,
        descending: bool = False,
    ) -> EntityList:
        """Select a subset of entities with a CEL selection expression — the
        engine side of the selection language. Supports
        type/attribute predicates plus observation functions
        (`has_obs`/`latest`/`avg`/…) and `related(entity, rel)` with boolean
        logic, e.g. the warning view `entity.type == 'Well' &&
        has_obs(entity,'gas_rate') && latest(entity,'gas_rate') < 50000`.
        Attribute/type predicates push down to the source; only
        observation/`related` predicates are evaluated per entity, over the
        already-narrowed set. `types` narrows the scan; omit to infer from the
        expression.

        `project` computes named scalar columns per matched entity (each a CEL
        expression over the same functions) onto each stub's `.computed`;
        `order_by` (a projection column name or its own CEL expression) plus
        `descending` rank the result. When ranking, `limit` truncates the sorted
        output (the scan runs over the whole narrowed set first); otherwise
        `limit` bounds results and the per-entity scan directly.
        """
        from henosis.engine import selection

        items = selection.select_entities(
            self,
            expression,
            types=types,
            limit=limit,
            project=project,
            order_by=order_by,
            descending=descending,
        )
        return EntityList(items=items, total=len(items), limit=limit, offset=0)

    def aggregate(
        self,
        expression: str,
        group_by: str,
        types: list[str] | None = None,
        metric: str | None = None,
        aggregate: str = "count",
        limit: int = 10000,
    ) -> list[EntityGroup]:
        """Bounded group-by over a selected set: group the entities matching the
        CEL `expression` by the scalar `group_by` expression and return one
        `EntityGroup` per key, ranked by the aggregate descending. `aggregate`
        is `count` (default) or sum/avg/min/max over the `metric` CEL expression.
        A summarisation of an already-scoped set — NOT an open-ended query engine
        (fixed aggregates, no joins, hard group cap; see selection._MAX_GROUPS).
        Answers "how many wells per status", "average gas_rate per field" in one
        call instead of fetching every entity and tallying client-side."""
        from henosis.engine import selection

        return selection.aggregate_entities(
            self,
            expression,
            group_by,
            types=types,
            metric=metric,
            aggregate=aggregate,
            limit=limit,
        )

    def get_facet_values(self, type: str, field: str, limit: int = 100) -> FacetValuesResult:
        """Distinct values of one sourced field, with occurrence counts, most
        common first — populates a filter facet's value picker (e.g. the set
        of operators, or the well statuses actually present). Enum fields also
        carry their full declared domain in get_type; this reflects what
        values actually occur in the source. Current rows only (SCD2
        `valid_to IS NULL`).
        """
        binding = self._require_binding(type)
        if field not in binding.column_mapping:
            raise FieldNotFound(
                f"{field!r} is not a sourced field on {type!r} — facet values are only "
                f"available for sourced identity/state/spatial fields"
                + options_hint(field, binding.column_mapping.keys(), label="sourced fields")
            )
        attached = self._resolve_attached(binding)
        sql, params = planner.build_facet_values_query(binding, attached, field, limit)
        rows = self._execute(sql, params, binding.connection_name).fetchall()
        values = [FacetValue(value=r[0], count=r[1]) for r in rows if r[0] is not None]
        return FacetValuesResult(type=type, field=field, values=values)

    def list_actions(self, subject_type: str | None = None) -> list[ActionInfo]:
        """List declared actions as a caller's view: name, subject binding,
        and the parameter schema needed to build a form — never the routing
        target. With `subject_type`, return only actions whose subject may be
        that type (its `subject.target` contains it, or is unconstrained). Used
        by the Canvas action-launcher widget's action picker and by agents; no
        action is referenced by name in code."""
        con = self._session.con
        infos = [_action_info(r) for r in store.list_actions(con)]
        if subject_type is None:
            return infos
        return [a for a in infos if a.subject_target is None or subject_type in a.subject_target]

    def describe_action(self, name: str) -> ActionInfo:
        """Return one declared action's caller-facing schema (subject binding +
        parameters). Raises FieldNotFound if `name` is not a declared action —
        the same error perform_action raises for an unknown action."""
        con = self._session.con
        row = store.get_action(con, name)
        if row is None:
            raise FieldNotFound(f"{name!r} is not a declared action")
        return _action_info(row)

    def perform_action(
        self,
        action: str,
        subject_id: str | None = None,
        params: dict[str, Any] | None = None,
        requested_by: str = "api",
    ) -> ActionResult:
        """Dispatch a declared write action against its source system.

        Actions are addressed by name (globally unique). The optional
        `subject` — the distinguished entity the action acts on — is passed as
        `subject_id`; its type is inferred from the id's prefix and checked
        against the action's declared `subject.target`. The subject id
        (`{subject_id}`, and `{subject_raw_id}` with the prefix stripped) and
        the supplied `params` (`{name}`) are substituted into the `execute`
        statement as SQL literals, then run via the connector's execute
        mechanism (postgres/mysql `<type>_execute` pass-through, or a direct
        sqlite write). The source stays authoritative. An action declared
        `approval: required` is queued as a pending request instead (see
        decide_action_request); every request and outcome is in the action log.

        `{entity_id}`/`{entity_raw_id}` remain accepted as aliases of the
        subject placeholders, so pre-subject action YAML keeps working.
        """
        con = self._session.con
        decl = store.get_action(con, action)
        if decl is None:
            raise FieldNotFound(f"{action!r} is not a declared action")

        subject_type = self._resolve_action_subject(decl, subject_id)
        params = params or {}
        self._check_action_params(decl, params)
        log = self._action_log()
        record: dict[str, Any] = {
            "id": log.new_id(),
            "action": decl.name,
            "label": decl.label,
            "subject_id": subject_id,
            "subject_type": subject_type,
            "params": params,
            "requested_by": requested_by,
            "requested_at": action_log.now_iso(),
        }
        if decl.approval == "required":
            record.update(status="pending", updated_at=record["requested_at"])
            log.write(record)
            return ActionResult(
                action=decl.name,
                connection=decl.data_source.get("connection") or decl.data_source.get("output", ""),
                ok=True,
                subject_type=subject_type,
                subject_id=subject_id,
                status="pending_approval",
                request_id=record["id"],
            )
        return self._run_logged(decl, subject_type, record)

    def _action_log(self) -> action_log.ActionLog:
        if self._log is None:
            self._log = action_log.ActionLog(self._project_dir)
        return self._log

    def _check_action_params(self, decl: store.ActionRow, params: dict[str, Any]) -> None:
        declared = decl.parameters or {}
        unknown = set(params) - set(declared)
        if unknown:
            raise ActionParameterError(
                f"unknown parameter(s) for action {decl.name!r}: {sorted(unknown)} "
                f"(declared: {sorted(declared)})"
            )
        for name, spec in declared.items():
            if spec.get("required", False) and name not in params:
                raise ActionParameterError(
                    f"missing required parameter {name!r} for action {decl.name!r}"
                )

    def _run_logged(
        self, decl: store.ActionRow, subject_type: str | None, record: dict[str, Any]
    ) -> ActionResult:
        """Dispatch and append the outcome to the action log."""
        log = self._action_log()
        self._form_b_cache.clear()
        try:
            result = self._dispatch_action(
                decl, subject_type, record["subject_id"], record["params"]
            )
        except Exception as exc:
            log.write(
                {
                    **record,
                    "status": "failed",
                    "failure": str(exc),
                    "updated_at": action_log.now_iso(),
                }
            )
            raise
        log.write(
            {
                **record,
                "status": "done" if result.ok else "failed",
                "rows_affected": result.rows_affected,
                "run_id": result.run_id,
                "updated_at": action_log.now_iso(),
            }
        )
        return dataclasses.replace(result, request_id=record["id"])

    def list_action_requests(
        self, status: str | None = None, subject_id: str | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        """Action requests, newest first: pending ones and the record of every
        dispatch (who asked, who approved, what happened)."""
        return self._action_log().list(status=status, subject_id=subject_id, limit=limit)

    def decide_action_request(
        self, request_id: str, approve: bool, decided_by: str = "api", note: str | None = None
    ) -> dict[str, Any]:
        """Approve (and run) or reject a pending action request."""
        log = self._action_log()
        record = log.get(request_id)
        if record is None:
            raise FieldNotFound(f"no action request {request_id!r}")
        if record.get("status") != "pending":
            raise ActionParameterError(
                f"action request {request_id!r} is {record.get('status')}, not pending"
            )
        decided = {
            **record,
            "decided_by": decided_by,
            "decided_at": action_log.now_iso(),
            "note": note,
        }
        if not approve:
            return log.write({**decided, "status": "rejected", "updated_at": decided["decided_at"]})
        decl = store.get_action(self._session.con, record["action"])
        if decl is None:
            raise FieldNotFound(f"{record['action']!r} is no longer a declared action")
        try:
            self._run_logged(decl, record.get("subject_type"), decided)
        except Exception:
            pass
        return log.get(request_id) or decided

    def _dispatch_action(
        self,
        decl: store.ActionRow,
        subject_type: str | None,
        subject_id: str | None,
        params: dict[str, Any],
    ) -> ActionResult:
        action = decl.name
        con = self._session.con
        if "component" in decl.data_source:
            return self._perform_python_action(decl, subject_type, subject_id, params)

        connection_name = decl.data_source["connection"]
        info = store.get_connection(con, connection_name)
        if info is None:
            raise ConnectionNotFound(
                f"action {action!r} binds unknown connection {connection_name!r}"
            )
        connector = duckdb_ext.get_connector(info.connection_type)
        if connector is None or not connector.supports_actions:
            raise ActionNotSupported(
                f"action {action!r} binds connection {connection_name!r} of type "
                f"{info.connection_type!r}, which has no execute mechanism (actions "
                f"need an ATTACH-catalog connector: sqlite/postgres/mysql)"
            )
        self._resolve_attached_by_name(connection_name)

        bindings = self._bind_action_literals(decl, subject_type, subject_id, params)
        statement = _substitute_action_placeholders(decl.data_source["execute"], bindings)
        exec_sql = connector.build_execute_sql(connection_name, statement)
        writer = registry.open_writer(con, connection_name, self._project_dir)
        try:
            cur = writer.execute(exec_sql)
            rows_affected = _changed_row_count(cur)
        except duckdb.Error as e:
            raise ConnectorError(
                f"action {action!r} failed against {connection_name!r}: {e}"
            ) from e
        finally:
            writer.close()
        return ActionResult(
            action=action,
            connection=connection_name,
            ok=True,
            subject_type=subject_type,
            subject_id=subject_id,
            rows_affected=rows_affected,
        )

    def _resolve_action_subject(self, decl: store.ActionRow, subject_id: str | None) -> str | None:
        """Validate the dispatched subject against the action's declared
        `subject_target` and return the resolved subject EntityType (or None
        for a subject-less dispatch). The subject type is inferred from the
        id's prefix — no separate `type` argument is needed."""
        if subject_id is None:
            if decl.subject_required:
                raise ActionParameterError(
                    f"action {decl.name!r} requires a subject entity (declared "
                    f"subject.required) — none was supplied"
                )
            return None

        primary = store.resolve_entity_type_by_id_prefix(self._session.con, subject_id)
        subject_type = primary.entity_type_name if primary is not None else None
        allowed = decl.subject_target
        if allowed is not None and subject_type not in allowed:
            raise ActionParameterError(
                f"action {decl.name!r} subject {subject_id!r} resolves to type "
                f"{subject_type!r}, which is not an allowed subject.target "
                f"({sorted(allowed)})"
            )
        return subject_type

    def _perform_python_action(
        self,
        decl: store.ActionRow,
        subject_type: str | None,
        subject_id: str | None,
        params: dict[str, Any],
    ) -> ActionResult:
        """Dispatch a `python`-form action to its logic component in-process.

        Validates caller params against the declared `parameters`, mints a
        serializable `ComponentJob` (carrying the subject as entity_type/
        entity_id), and runs it through the InProcessLauncher (tier 0 — the
        component gets a read-only façade over this live engine). The component
        writes the store it owns; that store federates back in on the read
        side. Returns the run's summary, not a source response — a heavy
        component is a job."""
        from henosis.components import (
            ComponentJob,
            ComponentNotFound,
            InProcessLauncher,
            get_component,
            register_project_components,
        )

        declared = decl.parameters or {}
        unknown = set(params) - set(declared)
        if unknown:
            raise ActionParameterError(
                f"unknown parameter(s) for action {decl.name!r}: {sorted(unknown)} "
                f"(declared: {sorted(declared)})"
            )
        for name, spec in declared.items():
            if spec.get("required", False) and name not in params:
                raise ActionParameterError(
                    f"missing required parameter {name!r} for action {decl.name!r}"
                )

        binding = decl.data_source
        job = ComponentJob(
            run_id=uuid.uuid4().hex,
            component=binding["component"],
            action=decl.name,
            entity_type=subject_type,
            entity_id=subject_id,
            params=params,
        )
        try:
            get_component(binding["component"])
        except ComponentNotFound:
            register_project_components(self._project_dir)

        launcher = InProcessLauncher(self, self._project_dir)
        result = launcher.launch(job)
        return ActionResult(
            action=decl.name,
            connection=binding["output"],
            ok=result.status != "failed",
            subject_type=subject_type,
            subject_id=subject_id,
            rows_affected=result.rows_written,
            run_id=result.run_id,
            status=result.status,
        )

    def _bind_action_literals(
        self,
        decl: store.ActionRow,
        subject_type: str | None,
        subject_id: str | None,
        params: dict[str, Any],
    ) -> dict[str, str]:
        declared = decl.parameters or {}
        unknown = set(params) - set(declared)
        if unknown:
            raise ActionParameterError(
                f"unknown parameter(s) for action {decl.name!r}: {sorted(unknown)} "
                f"(declared: {sorted(declared)})"
            )
        bindings: dict[str, str] = {}
        primary = (
            store.resolve_entity_type(self._session.con, subject_type)
            if subject_type is not None
            else None
        )
        raw_id: str | None = None
        if subject_id is not None:
            bindings["subject_id"] = sql_literal(subject_id)
            bindings["entity_id"] = bindings["subject_id"]
            if primary is not None and subject_id.startswith(primary.id_prefix):
                raw_id = planner.strip_id_prefix(primary, subject_id)
                bindings["subject_raw_id"] = sql_literal(raw_id)
                bindings["entity_raw_id"] = bindings["subject_raw_id"]

        for name, spec in declared.items():
            if name not in params:
                if spec.get("required", False):
                    raise ActionParameterError(
                        f"missing required parameter {name!r} for action {decl.name!r}"
                    )
                continue
            bindings[name] = _action_param_literal(name, params[name], spec.get("type", "string"))

        for name, spec in (decl.inputs or {}).items():
            if primary is None or raw_id is None or subject_id is None:
                raise ActionParameterError(
                    f"action {decl.name!r} input {name!r} needs a subject whose id_prefix "
                    f"matches a single primary binding to resolve — got subject "
                    f"{subject_id!r} (type {subject_type!r})"
                )
            bindings[name] = _scalar_sql_literal(
                self._resolve_action_input(primary, subject_id, raw_id, spec)
            )
        return bindings

    def _resolve_action_input(
        self, primary: PrimaryBinding, entity_id: str, raw_id: str, spec: dict[str, Any]
    ) -> Any:
        if "traverse" in spec:
            return self._evaluate_action_traverse_input(primary, entity_id, spec)
        if "observation" in spec:
            return self._evaluate_derived_form_a(primary.entity_type_name, entity_id, raw_id, spec)
        return self._evaluate_derived_form_b(primary.entity_type_name, raw_id, spec)

    def _evaluate_action_traverse_input(
        self, primary: PrimaryBinding, entity_id: str, spec: dict[str, Any]
    ) -> Any:
        rel_name = spec["traverse"]
        rel_binding = primary.relationship_mapping.get(rel_name)
        if rel_binding is None:
            raise FieldNotFound(
                f"action input traverse {rel_name!r} is not a bound relationship on "
                f"{primary.entity_type_name!r}"
            )
        values: list[Any] = []
        for target_id, _pose in self._resolve_relationship_targets(primary, rel_binding, entity_id):
            try:
                values.append(self.get_latest_observation(target_id, spec["observation"]).value)
            except EntityNotFound:
                continue
        if not values:
            return spec["default"]
        return _aggregate_scalar_values(values, spec["agg"])

    def get_entity_history(
        self,
        type: str,
        id: str,
        grain: str,
        from_: datetime,
        to: datetime,
        fields: list[str] | None = None,
    ) -> EntityHistoryResult:
        con = self._session.con
        binding = self._require_binding(type)
        if binding.valid_from_column is None or binding.valid_to_column is None:
            raise TemporalError(
                f"{type!r}'s primary binding declares no valid_from_column/valid_to_column — "
                f"get_entity_history isn't resolvable against an unversioned source"
            )
        attached = self._resolve_attached(binding)
        projection = planner.resolve_projection(con, binding, fields)
        raw_id = planner.strip_id_prefix(binding, id)
        sql, params = planner.build_entity_history_query(
            binding, attached, projection, grain, from_, to, raw_id
        )
        cur = self._execute(sql, params, binding.connection_name)
        columns = [d[0] for d in cur.description]
        rows = cur.fetchall()
        snapshots = mapper.rows_to_history_snapshots(columns, rows)
        return EntityHistoryResult(entity_id=id, grain=grain, snapshots=snapshots)

    def _resolve_observation_property(
        self, entity_type_name: str, property: str
    ) -> store.PropertyInfo:
        con = self._session.con
        prop = store.get_property(con, entity_type_name, "observations", property)
        if prop is None:
            raise FieldNotFound(
                f"{property!r} is not a declared observations property on {entity_type_name!r}"
            )
        if prop.data_source is None:
            raise FieldNotSupported(
                f"{property!r} has no data_source binding on {entity_type_name!r} — "
                f"hand-authored-only observations aren't fetchable yet"
            )
        if not any(
            k in prop.data_source
            for k in ("path_template", "table", "tag_template", "topic_template")
        ):
            raise NotImplementedError(
                f"observation {property!r} on {entity_type_name!r} uses an AF "
                f"binding, and PI AF bindings are not supported yet"
            )
        return prop

    def _resolve_obs_prop(
        self, entity_id: str, property: str
    ) -> tuple[str, store.PropertyInfo, str]:
        """(raw_id, property_info, raw_id) for an entity_id + observation name —
        the shared prelude of every observation read."""
        con = self._session.con
        binding = store.resolve_entity_type_by_id_prefix(con, entity_id)
        if binding is None:
            raise TypeNotFound(f"no EntityType's id_prefix matches {entity_id!r}")
        prop = self._resolve_observation_property(binding.entity_type_name, property)
        return binding.entity_type_name, prop, planner.strip_id_prefix(binding, entity_id)

    def _tag_connector(self, connection_name: str) -> tuple[ViewAttachedConnection, Any]:
        """The attached fallback connection + its live tag connector, or a clear
        error if `connection_name` isn't a tag (historian) source. A tag
        connector is duck-typed by `fetch_series`/`resolve_tag` — the engine
        stays free of any specific connector import (e.g. pi_web_api)."""
        attached = self._resolve_attached_by_name(connection_name)
        connector = getattr(attached, "connector", None)
        if not isinstance(attached, ViewAttachedConnection) or connector is None:
            raise ConnectorError(f"connection {connection_name!r} is not a fallback source")
        if not (hasattr(connector, "fetch_series") and hasattr(connector, "resolve_tag")):
            raise ConnectorError(
                f"connection {connection_name!r} is not a tag (historian) source — "
                f"its observation binding uses a tag_template"
            )
        return attached, connector

    def _resolve_observation_source(
        self,
        entity_id: str,
        raw_id: str,
        prop: store.PropertyInfo,
        from_: datetime | None,
        to: datetime | None,
    ) -> _ObsSource:
        """Resolve an observation binding to a from-clause the SQL builders read.

        A `tag_template` (historian) binding fetches the tag's recorded values
        over the [from_, to] window and registers them as a session DuckDB view
        (the connector's Arrow batch to `con.register`, nothing persisted); its
        view columns are the connector's fixed `ts`/`value`. Every other binding
        (`path_template`/`table`) carries its own timestamp and value column
        names (from_/to unused).
        """
        assert prop.data_source is not None
        ds = prop.data_source
        if "topic_template" in ds:
            hub, conn, topic = self._stream(entity_id, raw_id, prop)
            now = datetime.now(UTC)
            rows = hub.window(conn, topic, from_ or now - hub.retain(conn), to or now)
            rows = _stream_rows(rows, ds.get("field"))
            return self._register_stream_view(f"{topic}#{prop.name}", rows, prop.value_type)
        if "tag_template" in ds:
            if from_ is None or to is None:
                raise ConnectorError(
                    "a tag_template observation needs a time window to fetch — "
                    "use get_latest_observation for the current value"
                )
            tag_attached, connector = self._tag_connector(ds["connection"])
            tag = connector.resolve_tag(entity_id, ds["tag_template"])
            batch = connector.fetch_series(tag, from_, to)
            view = tag_attached.register(self._session.con, tag, batch)
            return _ObsSource(view, "", [], "ts", "value")
        attached = self._resolve_attached_by_name(ds["connection"])
        from_clause, where_sql, where_params = planner.resolve_observation_source(
            ds, attached, entity_id, raw_id, prop.name
        )
        return _ObsSource(
            from_clause, where_sql, where_params, ds["timestamp_column"], ds["value_column"]
        )

    def _stream(
        self, entity_id: str, raw_id: str, prop: store.PropertyInfo
    ) -> tuple[StreamHub, str, str]:
        """The running hub, connection and expanded topic for a topic-bound observation."""
        assert prop.data_source is not None
        ds = prop.data_source
        name = ds["connection"]
        info = store.get_connection(self._session.con, name)
        if info is None:
            raise ConnectionNotFound(f"no connection named {name!r} is declared")
        if info.connection_type not in STREAM_TYPES:
            raise ConnectorError(
                f"observation {prop.name!r} has a topic_template, but connection {name!r} is "
                f"{info.connection_type!r}, not a stream ({', '.join(sorted(STREAM_TYPES))})"
            )
        hub = hub_for(self._project_dir)
        settings = store.get_project_settings(self._session.con)
        config = registry._resolve_or_raise(
            info.config, get_backend_for_name(settings.secrets_backend), name
        )
        hub.ensure(
            name, info.connection_type, config, self._project_dir, float(ds.get("retain_hours", 24))
        )
        return hub, name, expand_topic(ds["topic_template"], entity_id, raw_id, prop.name)

    def _register_stream_view(
        self, topic: str, rows: list[tuple[datetime, Any]], value_type: str
    ) -> _ObsSource:
        """Buffered readings as a session view the observation SQL builders read."""
        import pyarrow as pa

        numeric = value_type in ("float", "integer")
        values = [_cast_stream(v, value_type) for _, v in rows]
        table = pa.table(
            {
                "ts": pa.array([t.replace(tzinfo=None) for t, _ in rows], pa.timestamp("us")),
                "value": pa.array(
                    values,
                    pa.float64()
                    if numeric
                    else pa.bool_()
                    if value_type == "boolean"
                    else pa.string(),
                ),
            }
        )
        view = "stream_" + uuid.uuid5(uuid.NAMESPACE_URL, topic).hex
        self._session.con.register(view, table)
        return _ObsSource(view, "", [], "ts", "value")

    def stream_bindings(
        self, type: str, properties: list[str] | None = None
    ) -> list[StreamBinding]:
        """A type's topic-bound observations (all, or those named), with their sources started.

        The SSE endpoint matches hub messages against these to know which entity and
        property each one is."""
        con = self._session.con
        binding = self._require_binding(type)
        props = [p for p in store.list_properties(con, type) if p.section == "observations"]
        if properties:
            unknown = set(properties) - {p.name for p in props}
            if unknown:
                raise FieldNotFound(f"no observations {sorted(unknown)} on {type!r}")
            props = [p for p in props if p.name in properties]
        out: list[StreamBinding] = []
        for p in props:
            ds = p.data_source or {}
            if "topic_template" not in ds:
                continue
            # Starts the source: a probe id expands the template; only the connection matters here.
            hub, conn, _topic = self._stream(f"{binding.id_prefix}_", "_", p)
            out.append(
                StreamBinding(
                    property=p.name,
                    value_type=p.value_type,
                    connection=conn,
                    pattern=topic_pattern(ds["topic_template"], p.name),
                    id_prefix=binding.id_prefix,
                    field=ds.get("field"),
                )
            )
        return out

    def file_watches(self, type: str, properties: list[str] | None = None) -> list[FileWatch]:
        """A type's observations read from local Parquet files, one file per entity:
        what `/v1/stream` watches so new rows are pushed as they land."""
        con = self._session.con
        props = [p for p in store.list_properties(con, type) if p.section == "observations"]
        if properties:
            props = [p for p in props if p.name in properties]
        props = [p for p in props if "path_template" in (p.data_source or {})]
        if not props:
            return []
        ids = [e.id for e in self.list_entities(type, fields=[], limit=100_000).items]
        out: list[FileWatch] = []
        for p in props:
            ds = p.data_source or {}
            attached = self._resolve_attached_by_name(ds.get("connection", ""))
            if not isinstance(attached, FileGlobAttachedConnection):
                continue
            if attached.reader_fn != "read_parquet":
                continue
            files: dict[str, str] = {}
            for eid in ids:
                path = Path(planner.resolve_observation_path(ds["path_template"], eid, p.name))
                files[str(path if path.is_absolute() else attached.base_path / path)] = eid
            out.append(
                FileWatch(p.name, p.value_type, ds["timestamp_column"], ds["value_column"], files)
            )
        return out

    def get_observations(
        self,
        entity_id: str,
        property: str,
        from_: datetime,
        to: datetime,
        resolution: str | None = None,
        aggregation: str = "mean",
    ) -> ObservationResult:
        _type, prop, raw_id = self._resolve_obs_prop(entity_id, property)
        assert prop.data_source is not None
        src = self._resolve_observation_source(entity_id, raw_id, prop, from_, to)
        if "topic_template" in prop.data_source:  # the buffer's times are naive UTC
            from_, to = _naive_utc(from_), _naive_utc(to)
        sql, params = planner.build_observations_query(
            src.from_clause,
            src.where_sql,
            src.where_params,
            src.ts_col,
            src.val_col,
            from_,
            to,
            resolution,
            aggregation,
            prop.value_type,
        )
        cur = self._execute(sql, params, prop.data_source["connection"])
        points = [Observation(at=r[0], value=r[1]) for r in cur.fetchall()]
        return ObservationResult(
            entity_id=entity_id,
            property=property,
            value_type=prop.value_type,
            points=points,
            crs=prop.crs,
        )

    def mix(
        self,
        expression: str,
        property: str,
        by: str,
        from_: datetime,
        to: datetime,
        resolution: str = "1h",
        split: list[str] | None = None,
    ) -> dict[str, Any]:
        """One observation summed across the selected entities per time bucket,
        split by the value of field `by` (e.g. output_mw by fuel). Groups named in
        `split` put negative values in a separate `<group>__negative` group."""
        ref = by if by.startswith("entity.") else f"entity.{by}"
        items = self.select(expression, project={"group": ref}, limit=100_000).items
        totals: dict[str, dict[datetime, float]] = {}
        for item in items:
            group = str((item.computed or {}).get("group") or "unknown")
            try:
                points = self.get_observations(item.id, property, from_, to, resolution).points
            except HenosisError:
                continue
            for p in points:
                if isinstance(p.value, (int, float)):
                    key = (
                        f"{group}__negative" if split and group in split and p.value < 0 else group
                    )
                    series = totals.setdefault(key, {})
                    series[p.at] = series.get(p.at, 0.0) + float(p.value)
        groups = sorted(totals, key=lambda g: -sum(totals[g].values()))
        times = sorted({t for s in totals.values() for t in s})
        return {
            "property": property,
            "by": by,
            "resolution": resolution,
            "groups": groups,
            "points": [
                {"at": t, "values": {g: totals[g].get(t, 0.0) for g in groups}} for t in times
            ],
        }

    def get_latest_observation(self, entity_id: str, property: str) -> Observation:
        _type, prop, raw_id = self._resolve_obs_prop(entity_id, property)
        assert prop.data_source is not None
        if "topic_template" in prop.data_source:
            hub, conn, topic = self._stream(entity_id, raw_id, prop)
            reading = latest_stream_reading(hub, conn, topic, prop.data_source.get("field"))
            if reading is None:
                raise EntityNotFound(f"no observation data for {entity_id!r}.{property!r}")
            return Observation(at=reading[0], value=_cast_stream(reading[1], prop.value_type))
        if "tag_template" in prop.data_source:
            _attached, connector = self._tag_connector(prop.data_source["connection"])
            tag = connector.resolve_tag(entity_id, prop.data_source["tag_template"])
            latest = connector.fetch_latest(tag)
            if latest is None:
                raise EntityNotFound(f"no observation data for {entity_id!r}.{property!r}")
            ts, value = latest
            return Observation(at=datetime.fromisoformat(ts), value=value)
        src = self._resolve_observation_source(entity_id, raw_id, prop, None, None)
        sql, params = planner.build_latest_observation_query(
            src.from_clause, src.where_sql, src.where_params, src.ts_col, src.val_col
        )
        row = self._execute(sql, params, prop.data_source["connection"]).fetchone()
        if row is None:
            raise EntityNotFound(f"no observation data for {entity_id!r}.{property!r}")
        return Observation(at=row[0], value=row[1])

    def get_latest_observations(
        self, entity_ids: Sequence[str], property: str
    ) -> dict[str, Observation]:
        """`get_latest_observation` for many entities: one read per Parquet-file binding, one
        read each otherwise. Entities without the property or without data are left out."""
        con = self._session.con
        by_type: dict[str, list[str]] = {}
        bindings: dict[str, PrimaryBinding | None] = {}
        for eid in entity_ids:
            prefix = eid.split(":", 1)[0]
            if prefix not in bindings:
                bindings[prefix] = store.resolve_entity_type_by_id_prefix(con, eid)
            if (binding := bindings[prefix]) is not None:
                by_type.setdefault(binding.entity_type_name, []).append(eid)
        out: dict[str, Observation] = {}
        for type_name, ids in by_type.items():
            try:
                prop = self._resolve_observation_property(type_name, property)
            except HenosisError:
                continue
            ds = prop.data_source or {}
            batched: dict[str, Observation] | None = None
            if "path_template" in ds:
                batched = self._latest_from_files(ids, prop)
            elif "table" in ds and "entity_id_column" in ds:
                binding = bindings[ids[0].split(":", 1)[0]]
                assert binding is not None
                batched = self._latest_from_table(ids, prop, binding)
            if batched is not None:
                out.update(batched)
                continue
            for eid in ids:
                try:
                    out[eid] = self.get_latest_observation(eid, property)
                except HenosisError:
                    pass
        return out

    def get_window_stats(
        self, entity_ids: Sequence[str], property: str, start: datetime, end: datetime
    ) -> dict[str, dict[str, float]]:
        """avg/min/max/sum/count of `property` over [start, end] for many entities: one grouped
        query per type where the binding allows it, per entity otherwise. Entities without data
        are left out."""
        con = self._session.con
        by_type: dict[str, list[str]] = {}
        bindings: dict[str, PrimaryBinding | None] = {}
        for eid in entity_ids:
            prefix = eid.split(":", 1)[0]
            if prefix not in bindings:
                bindings[prefix] = store.resolve_entity_type_by_id_prefix(con, eid)
            if (binding := bindings[prefix]) is not None:
                by_type.setdefault(binding.entity_type_name, []).append(eid)
        out: dict[str, dict[str, float]] = {}
        for type_name, ids in by_type.items():
            try:
                prop = self._resolve_observation_property(type_name, property)
            except HenosisError:
                continue
            binding = bindings[ids[0].split(":", 1)[0]]
            assert binding is not None
            batched = self._window_stats_batch(ids, prop, binding, start, end)
            if batched is not None:
                out.update(batched)
                continue
            for eid in ids:
                try:
                    points = self.get_observations(eid, property, start, end).points
                except HenosisError:
                    continue
                if stats := _window_stats([p.value for p in points]):
                    out[eid] = stats
        return out

    def _window_stats_batch(
        self,
        entity_ids: list[str],
        prop: store.PropertyInfo,
        binding: PrimaryBinding,
        start: datetime,
        end: datetime,
    ) -> dict[str, dict[str, float]] | None:
        """One grouped read for a table or local-Parquet binding; None to go per entity."""
        ds = prop.data_source or {}
        attached = self._resolve_attached_by_name(ds.get("connection", ""))
        keys: dict[str, str]
        if "table" in ds and "entity_id_column" in ds:
            keys = {planner.strip_id_prefix(binding, eid): eid for eid in entity_ids}
            try:
                sql, params = planner.build_window_stats_table_batch_query(
                    ds, attached, list(keys), start, end
                )
            except HenosisError:
                return None
        elif (
            "path_template" in ds
            and isinstance(attached, FileGlobAttachedConnection)
            and attached.reader_fn == "read_parquet"
        ):
            keys = {}
            for eid in entity_ids:
                path = Path(planner.resolve_observation_path(ds["path_template"], eid, prop.name))
                path = path if path.is_absolute() else attached.base_path / path
                if path.is_file():
                    keys[str(path)] = eid
            if not keys:
                return {}
            sql, params = planner.build_window_stats_per_file_query(
                ds["timestamp_column"], ds["value_column"], list(keys), start, end
            )
        else:
            return None
        try:
            rows = self._session.con.execute(sql, params).fetchall()
        except (duckdb.Error, HenosisError):
            return None
        out: dict[str, dict[str, float]] = {}
        for key, *values in rows:
            owner = keys.get(str(key))
            if owner is None or not values[-1]:
                continue
            out[owner] = {a: float(v) for a, v in zip(planner.WINDOW_STATS, values, strict=True)}
        return out

    def _latest_from_table(
        self, entity_ids: list[str], prop: store.PropertyInfo, binding: PrimaryBinding
    ) -> dict[str, Observation] | None:
        """Newest row per entity of a table binding, in one query; None if the read fails."""
        ds = prop.data_source or {}
        raw = {planner.strip_id_prefix(binding, eid): eid for eid in entity_ids}
        attached = self._resolve_attached_by_name(ds["connection"])
        try:
            _from, sql = planner.resolve_observation_table_batch(ds, attached, list(raw))
            rows = self._session.con.execute(sql).fetchall()
        except (duckdb.Error, HenosisError):
            return None
        return {
            raw[str(r)]: Observation(at=at, value=v)
            for r, at, v in rows
            if at is not None and str(r) in raw
        }

    def _latest_from_files(
        self, entity_ids: list[str], prop: store.PropertyInfo
    ) -> dict[str, Observation] | None:
        """Newest row of each entity's own Parquet file, in one query; None when the binding
        isn't a local Parquet directory or the combined read fails (callers then go one by one)."""
        ds = prop.data_source or {}
        attached = self._resolve_attached_by_name(ds["connection"])
        if not isinstance(attached, FileGlobAttachedConnection):
            return None
        if attached.reader_fn != "read_parquet":
            return None
        files: dict[str, str] = {}
        for eid in entity_ids:
            path = Path(planner.resolve_observation_path(ds["path_template"], eid, prop.name))
            path = path if path.is_absolute() else attached.base_path / path
            if path.is_file():
                files[str(path)] = eid
        if not files:
            return {}
        sql = planner.build_latest_per_file_query(ds["timestamp_column"], ds["value_column"])
        try:
            rows = self._session.con.execute(sql, [list(files)]).fetchall()
        except duckdb.Error:
            return None
        return {files[f]: Observation(at=at, value=v) for f, at, v in rows if at is not None}

    def _evaluate_derived_state(self, binding: PrimaryBinding, entity_id: str, name: str) -> Any:
        con = self._session.con
        prop = store.get_property(con, binding.entity_type_name, "state", name)
        assert prop is not None and prop.derived_from is not None
        derived = prop.derived_from
        raw_id = planner.strip_id_prefix(binding, entity_id)

        input_values = {
            input_name: self._evaluate_derived_input(binding, entity_id, raw_id, spec)
            for input_name, spec in derived["inputs"].items()
        }
        return self._combine_derived(binding, input_values, derived["expr"])

    def _evaluate_derived_input(
        self, binding: PrimaryBinding, entity_id: str, raw_id: str, spec: dict[str, Any]
    ) -> Any:
        if "observation" in spec:
            return self._evaluate_derived_form_a(binding.entity_type_name, entity_id, raw_id, spec)
        if "attribute" in spec:
            return self._evaluate_derived_attribute(binding, entity_id, spec)
        return self._evaluate_derived_form_b(binding.entity_type_name, raw_id, spec)

    def _combine_derived(
        self, binding: PrimaryBinding, input_values: dict[str, Any], expr: str
    ) -> Any:
        sql, params = planner.build_derived_combine_query(input_values, expr)
        row = self._execute(sql, params, binding.connection_name).fetchone()
        assert row is not None
        # All-literal inputs make DuckDB return DECIMAL, which JSON-serialises as a string.
        return float(row[0]) if isinstance(row[0], Decimal) else row[0]

    def _evaluate_derived_states(
        self, binding: PrimaryBinding, entity_ids: list[str], name: str
    ) -> dict[str, Any]:
        """`_evaluate_derived_state` for many entities of one type: one read per input where the
        source allows it (per entity otherwise), then one combine query per 500 entities."""
        prop = store.get_property(self._session.con, binding.entity_type_name, "state", name)
        assert prop is not None and prop.derived_from is not None
        derived = prop.derived_from
        inputs: dict[str, dict[str, Any]] = {}
        for input_name, spec in derived["inputs"].items():
            values = self._derived_input_batch(binding, entity_ids, spec) or {}
            for eid in entity_ids:
                if eid not in values:
                    try:
                        values[eid] = self._evaluate_derived_input(
                            binding, eid, planner.strip_id_prefix(binding, eid), spec
                        )
                    except HenosisError:
                        values[eid] = _FAILED
            inputs[input_name] = values
        names = list(inputs)
        out: dict[str, Any] = {}
        failed = {eid for v in inputs.values() for eid, x in v.items() if x is _FAILED}
        out.update(dict.fromkeys(failed))
        todo = [eid for eid in entity_ids if eid not in failed]
        for start in range(0, len(todo), 500):
            chunk = todo[start : start + 500]
            rows = [[eid, *(inputs[n][eid] for n in names)] for eid in chunk]
            sql, params = planner.build_derived_combine_batch_query(names, rows, derived["expr"])
            try:
                result = self._execute(sql, params, binding.connection_name).fetchall()
            except (duckdb.Error, HenosisError):  # e.g. inputs of mixed types across rows
                for eid in chunk:
                    values = {n: inputs[n][eid] for n in names}
                    out[eid] = self._combine_derived(binding, values, derived["expr"])
                continue
            for eid, value in result:
                out[eid] = float(value) if isinstance(value, Decimal) else value
        return out

    def _derived_input_batch(
        self, binding: PrimaryBinding, entity_ids: list[str], spec: dict[str, Any]
    ) -> dict[str, Any] | None:
        """One derived input for many entities in one read, or None to go per entity; ids left
        out go per entity."""
        type_name = binding.entity_type_name
        default = spec.get("default")
        if "attribute" in spec:
            section, _, field = spec["attribute"].partition(".")
            found = self.get_entities(type_name, entity_ids, fields=[spec["attribute"]])
            out = {}
            for eid in entity_ids:
                value = getattr(found[eid], section, {}).get(field) if eid in found else None
                out[eid] = default if value is None else value
            return out
        if "observation" not in spec:
            plan = self._form_b_plan(type_name, spec)
            fks = {
                self._form_b_fk(plan, planner.strip_id_prefix(binding, eid)): eid
                for eid in entity_ids
            }
            sql, params = planner.build_derived_form_b_grouped_query(
                plan["attached"],
                plan["other"].source_table,
                plan["fk_column"],
                plan["occurred_at_sql"],
                plan["filter_sql"],
                spec.get("window"),
                plan["agg"],
                plan["value_sql"],
                fk_values=list(fks),
            )
            rows = self._execute(sql, params, plan["other"].connection_name).fetchall()
            empty = 0 if plan["agg"] == "count" else default
            out = dict.fromkeys(entity_ids, empty)
            out.update((fks[str(fk)], v) for fk, v in rows if v is not None and str(fk) in fks)
            return out
        if spec.get("agg") == "latest":
            latest = self.get_latest_observations(entity_ids, spec["observation"])
            return {eid: obs.value for eid, obs in latest.items()}
        prop = self._resolve_observation_property(type_name, spec["observation"])
        ds = prop.data_source or {}
        attached = self._resolve_attached_by_name(ds["connection"])
        if "path_template" in ds:
            if not (
                isinstance(attached, FileGlobAttachedConnection)
                and attached.reader_fn == "read_parquet"
            ):
                return None
            files: dict[str, str] = {}
            for eid in entity_ids:
                path = Path(planner.resolve_observation_path(ds["path_template"], eid, prop.name))
                path = path if path.is_absolute() else attached.base_path / path
                if path.is_file():
                    files[str(path)] = eid
            out = dict.fromkeys(entity_ids, default)
            if not files:
                return out
            sql, params = planner.build_derived_form_a_per_file_query(
                ds["timestamp_column"],
                ds["value_column"],
                spec["window"],
                spec["agg"],
                list(files),
            )
            try:
                rows = self._session.con.execute(sql, params).fetchall()
            except duckdb.Error:
                return None
            out.update((files[f], v) for f, v in rows if v is not None)
            return out
        if "table" in ds and "entity_id_column" in ds:
            raw = {planner.strip_id_prefix(binding, eid): eid for eid in entity_ids}
            try:
                sql, params = planner.build_derived_form_a_table_batch_query(
                    ds, attached, list(raw), spec["window"], spec["agg"]
                )
                rows = self._session.con.execute(sql, params).fetchall()
            except (duckdb.Error, HenosisError):
                return None
            out = dict.fromkeys(entity_ids, default)
            out.update((raw[str(r)], v) for r, v in rows if v is not None and str(r) in raw)
            return out
        return None

    def _evaluate_derived_attribute(
        self, binding: PrimaryBinding, entity_id: str, spec: dict[str, Any]
    ) -> Any:
        """Form C — the entity's own sourced identity/state column, read from its
        primary binding row. `default` covers a NULL/absent value so `expr` can
        assume non-NULL, matching Form A/B. The attribute is column-sourced (not
        derived), so this get_entity never re-enters derived evaluation."""
        section, _, field = spec["attribute"].partition(".")
        entity = self.get_entity(binding.entity_type_name, entity_id, fields=[spec["attribute"]])
        value = getattr(entity, section, {}).get(field)
        return spec["default"] if value is None else value

    def _evaluate_derived_form_a(
        self, entity_type_name: str, entity_id: str, raw_id: str, spec: dict[str, Any]
    ) -> Any:
        if spec.get("agg") == "latest":
            try:
                return self.get_latest_observation(entity_id, spec["observation"]).value
            except EntityNotFound:
                return spec["default"]
        prop = self._resolve_observation_property(entity_type_name, spec["observation"])
        assert prop.data_source is not None
        extra_where_params: list[Any]
        if "topic_template" in prop.data_source:
            now = datetime.now(UTC)
            src = self._resolve_observation_source(
                entity_id, raw_id, prop, now - planner._duration_to_timedelta(spec["window"]), now
            )
            from_clause, extra_where_sql, extra_where_params = src.from_clause, "", []
        else:
            attached = self._resolve_attached_by_name(prop.data_source["connection"])
            from_clause, extra_where_sql, extra_where_params = planner.resolve_observation_source(
                prop.data_source, attached, entity_id, raw_id, spec["observation"]
            )
        sql, params = planner.build_derived_form_a_query(
            from_clause,
            extra_where_sql,
            extra_where_params,
            prop.data_source["timestamp_column"],
            prop.data_source["value_column"],
            spec["window"],
            spec["agg"],
            spec["default"],
        )
        try:
            row = self._execute(sql, params, prop.data_source["connection"]).fetchone()
        except NoDataAvailable:
            return spec["default"]
        assert row is not None
        return row[0]

    def _form_b_plan(self, entity_type_name: str, spec: dict[str, Any]) -> dict[str, Any]:
        """What a Form B input reads: the other type's binding, FK column, and resolved SQL."""
        con = self._session.con
        inv = store.resolve_inverse_relationship(con, entity_type_name, spec["from"])
        if inv is None:
            raise FieldNotFound(
                f"derived_from Form B `from: {spec['from']}` does not resolve to any "
                f"relationship's inverse targeting {entity_type_name!r}"
            )
        other_binding = store.resolve_entity_type(con, inv.entity_type_name)
        if other_binding is None:
            raise FieldNotSupported(
                f"{inv.entity_type_name!r} (source of derived_from Form B's "
                f"{spec['from']!r}) has no data_source binding"
            )
        rel_binding = other_binding.relationship_mapping.get(inv.name)
        if rel_binding is None or "column" not in rel_binding:
            raise NotImplementedError(
                f"derived_from Form B against a via_table-bound inverse relationship "
                f"({inv.entity_type_name!r}.{inv.name!r}) is not supported yet: bind the "
                f"relationship with a foreign-key `column` instead of a `via_table`"
            )
        occurred_at_sql = None
        if spec.get("window") is not None:
            occurred_at_mapping = other_binding.column_mapping.get("identity.occurred_at")
            if occurred_at_mapping is None:
                raise FieldNotSupported(
                    f"{inv.entity_type_name!r} has no sourced identity.occurred_at column — "
                    f"derived_from Form B's window filter needs it"
                )
            occurred_at_sql = planner.column_sql(occurred_at_mapping)
        value_sql = None
        agg = spec.get("agg") or "count"
        if agg != "count":
            value_mapping = other_binding.column_mapping.get(spec.get("field") or "")
            if value_mapping is None:
                raise FieldNotSupported(
                    f"derived_from Form B field {spec.get('field')!r} is not a sourced column "
                    f"of {inv.entity_type_name!r}"
                )
            value_sql = planner.column_sql(value_mapping)
        filter_sql = planner.substitute_field_paths(spec["filter"], other_binding.column_mapping)
        own = store.resolve_entity_type(con, entity_type_name)
        return {
            "inv": inv,
            "other": other_binding,
            "attached": self._resolve_attached(other_binding),
            "fk_column": rel_binding["column"],
            "own_prefix": own.id_prefix if own else "",
            "rel_prefix": rel_binding.get("id_prefix", ""),
            "occurred_at_sql": occurred_at_sql,
            "filter_sql": filter_sql,
            "agg": agg,
            "value_sql": value_sql,
        }

    @staticmethod
    def _form_b_fk(plan: dict[str, Any], raw_id: str) -> str:
        """The FK column holds this entity's full id minus the relationship's own id_prefix."""
        full_id = plan["own_prefix"] + raw_id
        rel_prefix = plan["rel_prefix"]
        return full_id[len(rel_prefix) :] if full_id.startswith(rel_prefix) else full_id

    def _evaluate_derived_form_b(
        self, entity_type_name: str, raw_id: str, spec: dict[str, Any]
    ) -> Any:
        plan = self._form_b_plan(entity_type_name, spec)
        other, attached, agg = plan["other"], plan["attached"], plan["agg"]
        fk_value = self._form_b_fk(plan, raw_id)

        # Without source-side pushdown each entity would rescan the table, so compute every
        # entity's value in one grouped scan and keep it briefly for the rest of the page.
        if type(attached).scan is AttachedConnection.scan:
            key = (plan["inv"].entity_type_name, json.dumps(spec, sort_keys=True, default=str))
            hit = self._form_b_cache.get(key)
            if hit is None or time.monotonic() - hit[0] > _FORM_B_TTL_S:
                sql, params = planner.build_derived_form_b_grouped_query(
                    attached,
                    other.source_table,
                    plan["fk_column"],
                    plan["occurred_at_sql"],
                    plan["filter_sql"],
                    spec.get("window"),
                    agg,
                    plan["value_sql"],
                )
                rows = self._execute(sql, params, other.connection_name).fetchall()
                hit = (time.monotonic(), {str(fk): v for fk, v in rows})
                self._form_b_cache[key] = hit
            value = hit[1].get(fk_value)
            if value is None:
                return 0 if agg == "count" else spec["default"]
            return value

        sql, params = planner.build_derived_form_b_query(
            attached,
            other.source_table,
            plan["fk_column"],
            fk_value,
            plan["occurred_at_sql"],
            plan["filter_sql"],
            spec.get("window"),
            spec["default"],
            agg,
            plan["value_sql"],
        )
        row = self._execute(sql, params, other.connection_name).fetchone()
        assert row is not None
        return row[0]

    def list_types(self) -> list[EntityTypeSummary]:
        con = self._session.con
        return [
            EntityTypeSummary(
                name=r.name, extends=r.extends, abstract=r.abstract, description=r.description
            )
            for r in store.list_entity_types(con)
        ]

    def get_type(self, name: str) -> EntityTypeDetail:
        con = self._session.con
        et_row = store.get_entity_type(con, name)
        if et_row is None:
            raise TypeNotFound(f"no such EntityType: {name!r}")

        properties = store.list_properties(con, name)
        identity = [_property_detail(p) for p in properties if p.section == "identity"]
        state = [_property_detail(p) for p in properties if p.section == "state"]
        observations = [_property_detail(p) for p in properties if p.section == "observations"]

        spatial_row = store.get_entity_spatial(con, name)
        spatial = (
            {
                "geometry": spatial_row.geometry,
                "frame": spatial_row.frame,
                "crs": spatial_row.crs,
                "frame_of": spatial_row.frame_of,
                "from_observation": spatial_row.from_observation,
            }
            if spatial_row is not None
            else None
        )

        lifecycle_row = store.get_entity_lifecycle(con, name)
        lifecycle = (
            {"tracked": lifecycle_row.tracked, "states": lifecycle_row.states}
            if lifecycle_row is not None
            else None
        )

        documents = [
            {
                "name": d.name,
                "media_type": d.media_type,
                "cardinality": d.cardinality,
                "has_data_source": d.data_source is not None,
            }
            for d in store.list_entity_documents(con, name)
        ]

        relationships = [
            RelationshipDetail(
                name=r.name,
                target_type=r.target_type,
                cardinality=r.cardinality,
                temporal=r.temporal,
                inverse=r.inverse,
                target_types=list(r.target_types or ()) if r.is_polymorphic else None,
                kind=r.kind,
                pose=r.pose,
            )
            for r in store.list_relationship_types(con, name)
        ]

        return EntityTypeDetail(
            name=et_row.name,
            extends=et_row.extends,
            abstract=et_row.abstract,
            description=et_row.description,
            identity=identity,
            state=state,
            observations=observations,
            spatial=spatial,
            lifecycle=lifecycle,
            documents=documents,
            relationships=relationships,
            has_data_source=store.resolve_entity_type(con, name) is not None,
        )

    def get_sources(self) -> dict[str, Any]:
        """Where each type, field, relationship, observation and document is read from."""
        con = self._session.con
        types: dict[str, Any] = {}
        for et in store.list_entity_types(con):
            entry: dict[str, Any] = {}
            b = store.resolve_entity_type(con, et.name)
            if b is not None:
                entry = {
                    "connection": b.connection_name,
                    "connection_type": b.connection_type,
                    "table": b.source_table,
                    "id_column": b.id_column,
                    "fields": {p: _source_fields(m) for p, m in b.column_mapping.items()},
                    "relationships": {
                        n: _source_fields(m) for n, m in b.relationship_mapping.items()
                    },
                }
            obs = {
                p.name: _source_fields(p.data_source)
                for p in store.list_properties(con, et.name)
                if p.section == "observations" and p.data_source
            }
            docs = {
                d.name: _source_fields(d.data_source)
                for d in store.list_entity_documents(con, et.name)
                if d.data_source
            }
            if obs:
                entry["observations"] = obs
            if docs:
                entry["documents"] = docs
            if entry:
                types[et.name] = entry
        return {"types": types}

    def list_connections(self) -> list[ConnectionSummary]:
        return [
            ConnectionSummary(name=c.name, connection_type=c.connection_type)
            for c in store.list_connections(self._session.con)
        ]

    def test_connection(self, name: str) -> ConnectionTestResult:
        result = registry.test_connection(self._session.con, self._project_dir, name)
        if not result.ok:
            return result
        readings = self._readings_until(name)
        return dataclasses.replace(
            result,
            data_until=max(readings.values()) if readings else None,
            readings=readings or None,
        )

    def _readings_until(self, connection: str) -> dict[str, str]:
        """The newest reading time of each observation bound to `connection`, from
        one max() per binding (every entity's file at once for a path template)."""
        cached = self._until_cache.get(connection)
        if cached and time.monotonic() - cached[0] < _UNTIL_TTL_S:
            return cached[1]
        con = self._session.con
        queries: dict[tuple[str, str], str] = {}
        for et in store.list_entity_types(con):
            for p in store.list_properties(con, et.name):
                ds = p.data_source
                if p.section != "observations" or not ds or ds.get("connection") != connection:
                    continue
                if "path_template" in ds:
                    where = ds["path_template"].format(entity_id="*", property=p.name)
                elif "table" in ds:
                    where = ds["table"]
                else:
                    continue  # historian and stream readings have no cheap newest-time query
                queries.setdefault((where, ds["timestamp_column"]), p.name)
        out: dict[str, str] = {}
        try:
            attached = self._resolve_attached_by_name(connection) if queries else None
        except HenosisError:
            attached = None
        for (where, ts), prop in queries.items():
            if attached is None:
                break
            try:
                src = attached.from_clause(where)
                row = con.execute(f"SELECT max({planner._quote_ident(ts)}) FROM {src}").fetchone()
            except duckdb.Error:
                continue
            at = row[0] if row else None
            if isinstance(at, datetime):
                at = (at if at.tzinfo else at.replace(tzinfo=UTC)).isoformat(timespec="seconds")
                out[prop] = max(out.get(prop, at), at)
        self._until_cache[connection] = (time.monotonic(), out)
        return out

    def get_relationships(
        self,
        entity_id: str,
        relationship: str | None = None,
        direction: str = "outbound",
        target_type: str | None = None,
        filters: EntityFilters | None = None,
        fields: list[str] | None = None,
        *,
        type: str | None = None,
    ) -> RelationshipResult:
        """Entities related to `entity_id`. Outbound is live-federated against
        the source. Inbound ("who points at me") is resolved from the
        synced `graph_edges` index — sync-dependent and "as of last sync"
        (`synced_at`), not live. `both` unions the two; `relationship` filters
        by relationship name in either direction, `target_type` by the related
        entity's type."""
        if direction not in ("outbound", "inbound", "both"):
            raise ValueError(
                f"get_relationships(direction={direction!r}) must be 'outbound', "
                f"'inbound', or 'both'"
            )

        items: list[RelatedEntity] = []
        synced_at: str | None = None
        if direction in ("outbound", "both"):
            items.extend(
                self._outbound_relationships(
                    entity_id, relationship, target_type, filters, fields, type
                )
            )
        if direction in ("inbound", "both"):
            inbound_items, synced_at = self._inbound_relationships(
                entity_id, relationship, target_type, filters, fields
            )
            items.extend(inbound_items)

        return RelationshipResult(entity_id=entity_id, items=items, synced_at=synced_at)

    def _outbound_relationships(
        self,
        entity_id: str,
        relationship: str | None,
        target_type: str | None,
        filters: EntityFilters | None,
        fields: list[str] | None,
        type: str | None,
    ) -> list[RelatedEntity]:
        con = self._session.con
        if type is not None:
            binding = store.resolve_entity_type(con, type)
            if binding is None:
                raise TypeNotFound(f"no such EntityType (or no data_source): {type!r}")
        else:
            binding = store.resolve_entity_type_by_id_prefix(con, entity_id)
            if binding is None:
                raise TypeNotFound(f"no EntityType's id_prefix matches {entity_id!r}")

        rel_types = store.list_relationship_types(con, binding.entity_type_name)
        if relationship is not None:
            rel_types = [r for r in rel_types if r.name == relationship]
            if not rel_types:
                raise FieldNotFound(
                    f"{relationship!r} is not a declared relationship on "
                    f"{binding.entity_type_name!r}"
                )

        items: list[RelatedEntity] = []
        for rel in rel_types:
            if target_type is not None and target_type not in rel.targets:
                continue
            rel_binding = binding.relationship_mapping.get(rel.name)
            if rel_binding is None:
                raise FieldNotSupported(
                    f"relationship {rel.name!r} on {binding.entity_type_name!r} has no "
                    f"data_source binding; a hand-authored relationship is only readable "
                    f"from the graph index (`henosis sync`, then direction='inbound')"
                )
            for target_id, pose in self._resolve_relationship_targets(
                binding, rel_binding, entity_id
            ):
                resolved_type = rel.target_type
                if rel.is_polymorphic:
                    tgt_binding = store.resolve_entity_type_by_id_prefix(con, target_id)
                    if tgt_binding is None:
                        continue
                    resolved_type = tgt_binding.entity_type_name
                    if target_type is not None and resolved_type != target_type:
                        continue
                try:
                    target_entity = self.get_entity(resolved_type, target_id, fields=fields)
                except EntityNotFound:
                    continue
                if _entity_matches_filters(target_entity, filters):
                    items.append(
                        RelatedEntity(relationship=rel.name, target=target_entity, pose=pose)
                    )
        return items

    def get_related_ids(self, entity_ids: Sequence[str], relationship: str) -> dict[str, list[str]]:
        """Outbound `relationship` target ids for many entities, matching the ids
        `get_relationships` returns: one source read for the links, then one existence check per
        distinct target. Entities whose type lacks the relationship are left out."""
        con = self._session.con
        groups: dict[str, tuple[PrimaryBinding, list[str]]] = {}
        bindings: dict[str, PrimaryBinding | None] = {}
        for eid in entity_ids:
            prefix = eid.split(":", 1)[0]
            if prefix not in bindings:
                bindings[prefix] = store.resolve_entity_type_by_id_prefix(con, eid)
            if (binding := bindings[prefix]) is not None:
                groups.setdefault(binding.entity_type_name, (binding, []))[1].append(eid)
        exists: dict[str, bool] = {}
        out: dict[str, list[str]] = {}
        for type_name, (binding, ids) in groups.items():
            declared = store.list_relationship_types(con, type_name)
            rel = next((r for r in declared if r.name == relationship), None)
            rel_binding = binding.relationship_mapping.get(relationship) if rel else None
            if rel is None or rel_binding is None:
                continue
            raw = {planner.strip_id_prefix(binding, eid): eid for eid in ids}
            sql, params = planner.build_link_batch_query(
                binding, self._resolve_attached(binding), rel_binding, list(raw)
            )
            try:
                rows = self._session.con.execute(sql, params).fetchall()
            except duckdb.Error:
                continue
            prefix = rel_binding.get("id_prefix" if "column" in rel_binding else "via_to_prefix")
            found: dict[str, list[str]] = {eid: [] for eid in ids}
            seen: set[str] = set()
            for src, tgt in rows:
                owner = raw.get(str(src))
                # A foreign key is one value per entity: its first row, as fetchone() reads it.
                if owner is None or ("column" in rel_binding and owner in seen):
                    continue
                seen.add(owner)
                if tgt is None:
                    continue
                tid = f"{prefix or ''}{tgt}"
                if tid not in exists:
                    exists[tid] = self._target_exists(rel, tid)
                if exists[tid]:
                    found[owner].append(tid)
            out.update(found)
        return out

    def _target_exists(self, rel: Any, target_id: str) -> bool:
        """Whether a relationship target resolves, as `_outbound_relationships` checks it."""
        target_type = rel.target_type
        if rel.is_polymorphic:
            binding = store.resolve_entity_type_by_id_prefix(self._session.con, target_id)
            if binding is None:
                return False
            target_type = binding.entity_type_name
        try:
            self.get_entity(target_type, target_id)
        except EntityNotFound:
            return False
        return True

    def _inbound_relationships(
        self,
        entity_id: str,
        relationship: str | None,
        target_type: str | None,
        filters: EntityFilters | None,
        fields: list[str] | None,
    ) -> tuple[list[RelatedEntity], str | None]:
        """Entities that reference `entity_id`, from the synced `graph_edges`
        index (`to_id = entity_id`), hydrated live via get_entity. Each edge
        carries the *referrer's* own outbound relationship name. Returns the
        items and the "as of last sync" watermark bound (None if unsynced).
        `relationship` filters by that edge name; `target_type` by the
        referrer's entity type."""
        con = self._session.con
        sql = "SELECT from_id, relationship FROM graph_edges WHERE to_id = ?"
        params: list[Any] = [entity_id]
        if relationship is not None:
            sql += " AND relationship = ?"
            params.append(relationship)
        rows = con.execute(sql, params).fetchall()
        if not rows:
            return [], None

        node_types = self._node_types(con, {r[0] for r in rows})
        wanted = [
            (from_id, rel_name, node_types[from_id])
            for from_id, rel_name in rows
            if from_id in node_types and (target_type is None or node_types[from_id] == target_type)
        ]
        by_type: dict[str, list[str]] = {}
        for from_id, _rel, source_type in wanted:
            by_type.setdefault(source_type, []).append(from_id)
        found: dict[str, Entity] = {}
        for source_type, ids in by_type.items():
            found.update(self.get_entities(source_type, ids, fields=fields))
        items: list[RelatedEntity] = []
        involved: set[tuple[str, str]] = set()
        for from_id, rel_name, source_type in wanted:
            source_entity = found.get(from_id)
            if source_entity is None:
                continue
            if _entity_matches_filters(source_entity, filters):
                items.append(RelatedEntity(relationship=rel_name, target=source_entity, pose=None))
                involved.add((source_type, rel_name))

        return items, self._oldest_sync_watermark(involved)

    def _oldest_sync_watermark(self, pairs: set[tuple[str, str]]) -> str | None:
        """The oldest sync_state watermark across the (referrer_type,
        relationship) bindings behind these inbound results — the honest
        "no fresher than" bound. None if none is recorded."""
        con = self._session.con
        watermarks = [
            wm
            for et, rel in pairs
            if (wm := store.get_sync_watermark(con, et, section=rel)) is not None
        ]
        return min(watermarks).isoformat() if watermarks else None

    def sync(
        self,
        max_rows: int | None = None,
        progress: Callable[[str], None] | None = None,
    ) -> Any:
        """Materialise the graph edge index from the compiled relationship
        bindings, streaming each scan in bounded Arrow batches. Returns a
        `graph.sync.SyncReport`. `max_rows` (None = unbounded) optionally skips a
        source table larger than it; `progress` receives a line per
        node/relationship as it streams. See `henosis sync`."""
        from henosis.graph.sync import sync_graph

        return sync_graph(self, max_rows, progress)

    def graph_report(self) -> dict[str, object]:
        """Node/edge counts for `henosis graph`."""
        from henosis.graph import store as gstore

        return gstore.graph_report(self._session.con)

    _MAX_TRAVERSE_DEPTH = 50

    def traverse(
        self,
        start_id: str,
        relationship: str,
        *,
        max_depth: int = 4,
        max_nodes: int = 60,
        direction: str = "outbound",
        type: str | None = None,
    ) -> NetworkTrace:
        """Bounded, cycle-safe directed trace over one relationship's edges in
        the graph store — the Schematic widget's data path. Accumulates *all*
        nodes/edges within `max_depth` (not just the leaves), deduped so
        re-convergence is one node with multiple inbound edges. The generic
        heterogeneous-path traverse(path) stays deferred.

        `direction="outbound"` follows edges *away* from `start_id` (downstream,
        e.g. well → … → plant); `direction="inbound"` walks them *backward*
        (upstream, e.g. pipeline → the wells that feed it) — the same edge index
        read in reverse. Each traced node carries its `entity_type`, so "the
        Wells feeding this pipeline" is this one call, filtered to that type.
        """
        if direction not in ("outbound", "inbound"):
            raise ValueError(
                f"traverse direction must be 'outbound' or 'inbound', got {direction!r}"
            )
        if max_depth > self._MAX_TRAVERSE_DEPTH:
            raise TraversalError(
                f"max_depth {max_depth} exceeds the hard cap of {self._MAX_TRAVERSE_DEPTH}"
            )

        con = self._session.con
        binding = (
            store.resolve_entity_type(con, type)
            if type is not None
            else store.resolve_entity_type_by_id_prefix(con, start_id)
        )
        if binding is None:
            raise TypeNotFound(f"no EntityType matches {start_id!r}")
        origin_type = binding.entity_type_name
        if direction == "outbound":
            rel_types = {r.name for r in store.list_relationship_types(con, origin_type)}
            if relationship not in rel_types:
                raise FieldNotFound(
                    f"{relationship!r} is not a declared relationship on {origin_type!r}"
                )
        else:
            known = con.execute(
                "SELECT 1 FROM graph_edges WHERE relationship = ? LIMIT 1", [relationship]
            ).fetchone()
            if known is None:
                raise FieldNotFound(
                    f"{relationship!r} is not a synced relationship in the graph index — "
                    f"inbound traversal reads `graph_edges` (run `henosis sync`)"
                )

        rows = self._trace_levels(con, relationship, start_id, direction, max_depth)
        node_depth: dict[str, int] = {start_id: 0}
        depth_bound_hit = False
        for from_id, to_id, depth in rows:
            if depth == max_depth:
                depth_bound_hit = True
            far, near = (to_id, from_id) if direction == "outbound" else (from_id, to_id)
            node_depth[far] = min(node_depth.get(far, depth), depth)
            node_depth.setdefault(near, depth - 1)

        truncated: str | None = None
        kept = set(node_depth)
        if len(node_depth) > max_nodes:
            kept = {
                nid
                for nid, _ in sorted(node_depth.items(), key=lambda kv: (kv[1], kv[0]))[:max_nodes]
            }
            truncated = "count"
        elif depth_bound_hit:
            truncated = "depth"

        node_types = self._node_types(con, kept)
        nodes = [
            TracedNode(id=nid, entity_type=node_types.get(nid, origin_type), depth=d)
            for nid, d in sorted(node_depth.items(), key=lambda kv: (kv[1], kv[0]))
            if nid in kept
        ]
        edges = [
            TracedEdge(from_id=f, to_id=t, relationship=relationship)
            for f, t, _ in rows
            if f in kept and t in kept
        ]
        return NetworkTrace(
            origin=start_id,
            relationship=relationship,
            nodes=nodes,
            edges=edges,
            truncated=truncated,
            last_synced_at=store.get_sync_watermark(con, origin_type, section=relationship),
        )

    @staticmethod
    def _trace_levels(
        con: duckdb.DuckDBPyConnection,
        relationship: str,
        start_id: str,
        direction: str,
        max_depth: int,
    ) -> list[tuple[str, str, int]]:
        """(from_id, to_id, depth) edges reached level by level, one query per level; a node is
        expanded once, so merging networks stay linear in size."""
        near, far = ("from_id", "to_id") if direction == "outbound" else ("to_id", "from_id")
        seen = {start_id}
        frontier = [start_id]
        rows: list[tuple[str, str, int]] = []
        for depth in range(1, max_depth + 1):
            if not frontier:
                break
            ids = ", ".join(sql_literal(n) for n in frontier)
            edges = con.execute(
                f"SELECT from_id, to_id, {far} FROM graph_edges "
                f"WHERE relationship = ? AND {near} IN ({ids}) ORDER BY from_id, to_id",
                [relationship],
            ).fetchall()
            frontier = []
            for from_id, to_id, nxt in edges:
                rows.append((from_id, to_id, depth))
                if nxt not in seen:
                    seen.add(nxt)
                    frontier.append(nxt)
        return rows

    def impact(
        self,
        start_id: str,
        relationship: str,
        *,
        measures: Sequence[str] = (),
        max_nodes: int = 500,
    ) -> NetworkImpact:
        """What loses its path if `start_id` goes out of service, over one network
        relationship whose edges point along the flow. Downstream nodes with no other
        path from a source (no inbound edge) are cut off; upstream nodes with no other
        path to a sink (no outbound edge) are stranded. `measures` are observation
        properties summed (latest value) per type over the origin and affected nodes."""
        con = self._session.con
        rows = con.execute(
            "SELECT from_id, to_id FROM graph_edges WHERE relationship = ?", [relationship]
        ).fetchall()
        if not rows:
            raise FieldNotFound(
                f"{relationship!r} is not a synced relationship in the graph index "
                "(run `henosis sync`)"
            )
        down: dict[str, set[str]] = {}
        up: dict[str, set[str]] = {}
        for f, t in rows:
            down.setdefault(f, set()).add(t)
            up.setdefault(t, set()).add(f)
        if start_id not in down and start_id not in up:
            raise EntityNotFound(f"{start_id!r} is not on the {relationship!r} network")

        def reach(starts: Iterable[str], adj: dict[str, set[str]]) -> set[str]:
            seen = {s for s in starts if s != start_id}
            stack = list(seen)
            while stack:
                for n in adj.get(stack.pop(), ()):
                    if n != start_id and n not in seen:
                        seen.add(n)
                        stack.append(n)
            return seen

        nodes = set(down) | set(up)
        below = reach(down.get(start_id, ()), down)
        above = reach(up.get(start_id, ()), up)
        served = reach((n for n in nodes if n not in up), down)
        drained = reach((n for n in nodes if n not in down), up)
        cut = below - served
        stranded = above - drained - cut

        affected = (
            {start_id: "origin"}
            | dict.fromkeys(sorted(stranded), "upstream")
            | dict.fromkeys(sorted(cut), "downstream")
        )
        types = self._node_types(con, set(affected))
        origin_type = types.get(start_id)
        by_type: dict[str, list[str]] = {}
        for nid in affected:
            by_type.setdefault(types.get(nid, "Unknown"), []).append(nid)
        sums: dict[str, dict[str, float]] = {}
        for prop in measures:
            for eid, obs in self.get_latest_observations(list(affected), prop).items():
                if isinstance(obs.value, int | float) and not isinstance(obs.value, bool):
                    per = sums.setdefault(types.get(eid, "Unknown"), {})
                    per[prop] = per.get(prop, 0.0) + float(obs.value)
        totals = [
            ImpactTotal(entity_type=t, count=len(ids), sums=sums.get(t, {}))
            for t, ids in sorted(by_type.items(), key=lambda kv: (-len(kv[1]), kv[0]))
        ]
        listed = list(affected.items())[:max_nodes]
        return NetworkImpact(
            origin=start_id,
            relationship=relationship,
            nodes=[ImpactNode(n, types.get(n, "Unknown"), s) for n, s in listed],
            totals=totals,
            rerouted=len((below & served) | (above & drained)),
            truncated=len(affected) > max_nodes,
            last_synced_at=(
                store.get_sync_watermark(con, origin_type, section=relationship)
                if origin_type
                else None
            ),
        )

    def network_graph(
        self,
        *,
        relationship: str | None = None,
        type: str | None = None,
        ids: list[str] | None = None,
        max_nodes: int = 2000,
    ) -> NetworkGraph:
        """The un-centred "show everything" data path for the Graph and
        Schematic widgets. Reads the synced `graph_edges` index directly — no origin,
        no live federation — and returns the *induced subgraph* over a node
        set: a single `relationship` (the Schematic's `kind: network` view) or
        every relationship unioned (the Graph's whole neighbourhood), optionally
        restricted to one `type` or an explicit `ids` set (the filtered set).

        Induced means an edge is kept only when *both* endpoints survive the
        node restriction — mirroring the per-node `passesFilter` the List/Map
        widgets apply. "As of last sync" like every graph-store read.
        """
        con = self._session.con

        if relationship is not None and type is not None:
            rel_types = {r.name for r in store.list_relationship_types(con, type)}
            if relationship not in rel_types:
                raise FieldNotFound(f"{relationship!r} is not a declared relationship on {type!r}")

        node_type: dict[str, str] = {}
        if type is not None or ids is not None:
            clauses: list[str] = []
            params: list[Any] = []
            if type is not None:
                clauses.append("entity_type = ?")
                params.append(type)
            if ids is not None:
                if not ids:
                    return NetworkGraph(relationship=relationship, nodes=[], edges=[])
                placeholders = ", ".join("?" * len(ids))
                clauses.append(f"entity_id IN ({placeholders})")
                params.extend(ids)
            where = " AND ".join(clauses)
            for nid, nt in con.execute(
                f"SELECT entity_id, entity_type FROM graph_nodes WHERE {where}", params
            ).fetchall():
                node_type[nid] = nt
            allowed: set[str] | None = set(node_type)
        else:
            allowed = None

        edge_sql = "SELECT from_id, to_id, relationship FROM graph_edges"
        edge_params: list[Any] = []
        if relationship is not None:
            edge_sql += " WHERE relationship = ?"
            edge_params.append(relationship)
        edge_rows = con.execute(edge_sql, edge_params).fetchall()

        kept_edges: list[tuple[str, str, str]] = []
        involved_rels: set[str] = set()
        for from_id, to_id, rel in edge_rows:
            if allowed is not None and (from_id not in allowed or to_id not in allowed):
                continue
            kept_edges.append((from_id, to_id, rel))
            involved_rels.add(rel)

        node_ids: set[str] = set(node_type)
        for from_id, to_id, _ in kept_edges:
            node_ids.add(from_id)
            node_ids.add(to_id)

        truncated: str | None = None
        if len(node_ids) > max_nodes:
            node_ids = set(sorted(node_ids)[:max_nodes])
            kept_edges = [e for e in kept_edges if e[0] in node_ids and e[1] in node_ids]
            truncated = "count"

        missing = node_ids - set(node_type)
        if missing:
            node_type.update(self._node_types(con, missing))

        nodes = [
            GraphNode(id=nid, entity_type=node_type.get(nid, "unknown")) for nid in sorted(node_ids)
        ]
        edges = [TracedEdge(from_id=f, to_id=t, relationship=rel) for f, t, rel in kept_edges]
        last_synced_at = self._oldest_graph_watermark(con, involved_rels)
        return NetworkGraph(
            relationship=relationship,
            nodes=nodes,
            edges=edges,
            truncated=truncated,
            last_synced_at=last_synced_at,
        )

    def _oldest_graph_watermark(self, con: Any, relationships: set[str]) -> datetime | None:
        """Oldest sync watermark across every (entity_type, relationship)
        binding whose edges appear in the result — the honest "no fresher than"
        bound for an un-centred graph view. None if none is recorded."""
        if not relationships:
            return None
        placeholders = ", ".join("?" * len(relationships))
        rows = con.execute(
            f"SELECT last_sync_at FROM sync_state WHERE section IN ({placeholders}) "
            "AND last_sync_at IS NOT NULL",
            list(relationships),
        ).fetchall()
        stamps = [r[0] for r in rows if r[0] is not None]
        return min(stamps) if stamps else None

    def _node_types(self, con: Any, ids: set[str]) -> dict[str, str]:
        """entity_type per id from graph_nodes (bulk, for the traced set)."""
        if not ids:
            return {}
        placeholders = ", ".join("?" * len(ids))
        rows = con.execute(
            f"SELECT entity_id, entity_type FROM graph_nodes WHERE entity_id IN ({placeholders})",
            list(ids),
        ).fetchall()
        return {r[0]: r[1] for r in rows}

    def get_document(
        self, entity_id: str, document: str, *, type: str | None = None
    ) -> DocumentResult:
        """Retrieve one declared document's content (file-shaped bindings)
        or URL (table/url-shaped — NotImplementedError until a slice needs
        it)."""
        con = self._session.con
        if type is not None:
            if store.get_entity_type(con, type) is None:
                raise TypeNotFound(f"no such EntityType: {type!r}")
            entity_type_name = type
        else:
            binding = store.resolve_entity_type_by_id_prefix(con, entity_id)
            if binding is None:
                raise TypeNotFound(f"no EntityType's id_prefix matches {entity_id!r}")
            entity_type_name = binding.entity_type_name

        doc = next(
            (d for d in store.list_entity_documents(con, entity_type_name) if d.name == document),
            None,
        )
        if doc is None:
            raise FieldNotFound(f"{document!r} is not a declared document on {entity_type_name!r}")
        if doc.data_source is None:
            raise FieldNotSupported(
                f"document {document!r} on {entity_type_name!r} is declared but has no "
                f"data_source binding — not retrievable"
            )
        ds = doc.data_source
        if "path_template" not in ds:
            raise NotImplementedError(
                "table/url-shaped document bindings are spec'd but not implemented — "
                "only file-shaped (path_template) retrieval exists"
            )
        info = store.get_connection(con, ds["connection"])
        if info is None:
            raise ConnectionNotFound(f"no such connection: {ds['connection']!r}")

        relative_path = planner.resolve_document_path(ds["path_template"], entity_id)
        try:
            content = documents_reader.read_document(
                info.connection_type, info.config, relative_path, self._session.project_dir
            )
        except FileNotFoundError:
            raise DocumentNotFound(
                f"no document content for {entity_id!r} at {relative_path!r} "
                f"(connection {ds['connection']!r})"
            ) from None
        return DocumentResult(
            entity_id=entity_id,
            document=document,
            media_type=doc.media_type,
            content=content,
            url=None,
        )

    def _resolve_relationship_targets(
        self, binding: PrimaryBinding, rel_binding: dict[str, Any], entity_id: str
    ) -> list[tuple[str, dict[str, Any] | None]]:
        attached = self._resolve_attached(binding)
        raw_id = planner.strip_id_prefix(binding, entity_id)
        pose_column = rel_binding.get("pose_column")

        if "column" in rel_binding:
            sql, params = planner.build_fk_lookup_query(
                binding, attached, rel_binding["column"], raw_id, pose_column
            )
            row = self._execute(sql, params, binding.connection_name).fetchone()
            if row is None or row[0] is None:
                return []
            pose = _parse_pose(row[1]) if pose_column is not None else None
            id_prefix = rel_binding.get("id_prefix") or ""
            return [(f"{id_prefix}{row[0]}", pose)]

        sql, params = planner.build_via_table_query(
            attached,
            rel_binding["via_table"],
            rel_binding["via_from_column"],
            rel_binding["via_to_column"],
            raw_id,
            pose_column,
        )
        rows = self._execute(sql, params, binding.connection_name).fetchall()
        via_to_prefix = rel_binding.get("via_to_prefix") or ""
        return [
            (
                f"{via_to_prefix}{r[0]}",
                _parse_pose(r[1]) if pose_column is not None else None,
            )
            for r in rows
            if r[0] is not None
        ]
