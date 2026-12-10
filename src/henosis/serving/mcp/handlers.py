"""Dispatches MCP tool calls to `HenosisEngine`, independent of the `mcp`
package — every function takes plain, JSON-safe parameters and returns a plain
dict, so it is unit-testable with no `mcp` import. `server.py` is the only
module that knows about MCPServer and forwards params here.

Every function catches `HenosisError` (the full catalogue), the two bare
exception types the engine raises outside it (`NotImplementedError` for
traverse's inbound direction and other deferred paths, `ValueError` for a bad
`direction`, range-filter operator or malformed `at` string), and a final bare
`Exception`, returning `{"error": ..., "message": ...}` instead of raising.

Because errors are returned rather than raised, the MCP transport's `isError`
stays False even for a logical failure and the dict payload is self-describing.
"""

from __future__ import annotations

import base64
import dataclasses
import logging
import os
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

from henosis.engine.engine import HenosisEngine
from henosis.engine.types import EntityFilters, HenosisError
from henosis.serving.mcp import formats, instrumentation

logger = logging.getLogger(__name__)


def _internal_error(e: Exception) -> dict[str, Any]:
    """An unexpected failure: logged with its traceback, reported with its type."""
    logger.exception("unexpected error in a henosis tool call")
    return {"error": "InternalError", "message": f"{type(e).__name__}: {e}"}


def _safe(
    fn: Callable[[], dict[str, Any]],
    *,
    tool: str | None = None,
    args: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not instrumentation.enabled():
        try:
            return fn()
        except (HenosisError, NotImplementedError, ValueError) as e:
            return {"error": type(e).__name__, "message": str(e)}
        except Exception as e:
            return _internal_error(e)

    instrumentation.begin()
    start = time.perf_counter()
    is_error = False
    try:
        result = fn()
    except (HenosisError, NotImplementedError, ValueError) as e:
        result = {"error": type(e).__name__, "message": str(e)}
        is_error = True
    except Exception as e:
        result = _internal_error(e)
        is_error = True
    total_ms = (time.perf_counter() - start) * 1000.0
    instrumentation.record(
        server="engine",
        tool=tool,
        args=args,
        result=result,
        total_ms=total_ms,
        is_error=is_error,
    )
    return result


def _drop_null_computed(items: list[tuple[str, Any]]) -> dict[str, Any]:
    return {k: v for k, v in items if not (k in ("computed", "derived_from") and v is None)}


def _asdict(obj: Any) -> dict[str, Any]:
    if not instrumentation.enabled():
        return dataclasses.asdict(obj, dict_factory=_drop_null_computed)
    start = time.perf_counter()
    try:
        return dataclasses.asdict(obj, dict_factory=_drop_null_computed)
    finally:
        instrumentation.add_serialization_ms((time.perf_counter() - start) * 1000.0)


def _parse_at(at: str | None) -> datetime | None:
    return datetime.fromisoformat(at) if at is not None else None


def _parse_filters(filters: dict[str, Any] | None) -> EntityFilters | None:
    return EntityFilters(properties=filters) if filters is not None else None


def get_entity(
    engine: HenosisEngine,
    type: str,
    id: str,
    fields: list[str] | None = None,
    at: str | None = None,
) -> dict[str, Any]:
    def _call() -> dict[str, Any]:
        entity = engine.get_entity(type, id, fields=fields, at=_parse_at(at))
        return _asdict(entity)

    return _safe(
        _call, tool="get_entity", args={"type": type, "id": id, "fields": fields, "at": at}
    )


def list_entities(
    engine: HenosisEngine,
    type: str,
    filters: dict[str, Any] | None = None,
    fields: list[str] | None = None,
    at: str | None = None,
    limit: int = 50,
    offset: int = 0,
    format: str = "json",
) -> dict[str, Any]:
    def _call() -> dict[str, Any]:
        result = engine.list_entities(
            type,
            filters=_parse_filters(filters),
            fields=fields,
            at=_parse_at(at),
            limit=limit,
            offset=offset,
        )
        return formats.apply_format(_asdict(result), format)

    return _safe(
        _call,
        tool="list_entities",
        args={
            "type": type,
            "filters": filters,
            "fields": fields,
            "at": at,
            "limit": limit,
            "offset": offset,
            "format": format,
        },
    )


def search_entities(
    engine: HenosisEngine,
    query: str,
    types: list[str] | None = None,
    fields: list[str] | None = None,
    limit: int = 20,
    format: str = "json",
) -> dict[str, Any]:
    def _call() -> dict[str, Any]:
        result = engine.search_entities(query, types=types, fields=fields, limit=limit)
        return formats.apply_format(_asdict(result), format)

    return _safe(
        _call,
        tool="search_entities",
        args={"query": query, "types": types, "fields": fields, "limit": limit, "format": format},
    )


def count_entities(
    engine: HenosisEngine,
    type: str,
    filters: dict[str, Any] | None = None,
    at: str | None = None,
) -> dict[str, Any]:
    def _call() -> dict[str, Any]:
        count = engine.count_entities(type, filters=_parse_filters(filters), at=_parse_at(at))
        return {"count": count}

    return _safe(_call, tool="count_entities", args={"type": type, "filters": filters, "at": at})


def select(
    engine: HenosisEngine,
    expression: str,
    types: list[str] | None = None,
    limit: int = 200,
    project: dict[str, str] | None = None,
    order_by: str | None = None,
    descending: bool = False,
    format: str = "json",
) -> dict[str, Any]:
    def _call() -> dict[str, Any]:
        return formats.apply_format(
            _asdict(
                engine.select(
                    expression,
                    types=types,
                    limit=limit,
                    project=project,
                    order_by=order_by,
                    descending=descending,
                )
            ),
            format,
        )

    return _safe(
        _call,
        tool="select",
        args={
            "expression": expression,
            "types": types,
            "limit": limit,
            "project": project,
            "order_by": order_by,
            "descending": descending,
            "format": format,
        },
    )


def aggregate(
    engine: HenosisEngine,
    expression: str,
    group_by: str,
    types: list[str] | None = None,
    metric: str | None = None,
    aggregate: str = "count",
    limit: int = 10000,
    format: str = "json",
) -> dict[str, Any]:
    def _call() -> dict[str, Any]:
        groups = engine.aggregate(
            expression,
            group_by,
            types=types,
            metric=metric,
            aggregate=aggregate,
            limit=limit,
        )
        rows = [_asdict(g) for g in groups]
        ids = {g.key for g in groups if isinstance(g.key, str) and ":" in g.key}
        if ids:
            names = _names(engine, engine._node_types(engine._session.con, ids))
            for row in rows:
                if row["key"] in names:
                    row["name"] = names[row["key"]]
        result = {"group_by": group_by, "aggregate": aggregate, "groups": rows}
        return formats.apply_format(result, format)

    return _safe(
        _call,
        tool="aggregate",
        args={
            "expression": expression,
            "group_by": group_by,
            "types": types,
            "metric": metric,
            "aggregate": aggregate,
            "limit": limit,
            "format": format,
        },
    )


def get_facet_values(
    engine: HenosisEngine,
    type: str,
    field: str,
    limit: int = 100,
    format: str = "json",
) -> dict[str, Any]:
    def _call() -> dict[str, Any]:
        result = engine.get_facet_values(type, field, limit=limit)
        return formats.apply_format(_asdict(result), format)

    return _safe(
        _call,
        tool="get_facet_values",
        args={"type": type, "field": field, "limit": limit, "format": format},
    )


def list_types(engine: HenosisEngine) -> dict[str, Any]:
    def _call() -> dict[str, Any]:
        return {"types": [_asdict(t) for t in engine.list_types()]}

    return _safe(_call, tool="list_types", args={})


def list_types_outline(engine: HenosisEngine) -> dict[str, Any]:
    """MCP variant of list_types: each type with its field outline (REST keeps the plain shape)."""

    def _call() -> dict[str, Any]:
        return {"types": [_type_outline(engine, t) for t in engine.list_types()]}

    return _safe(_call, tool="list_types", args={})


def _type_outline(engine: HenosisEngine, summary: Any) -> dict[str, Any]:
    """A type's summary plus the names of its fields, observations and relationships,
    so most questions can skip get_type. Derived fields are suffixed with `*`."""
    out = _compact(_asdict(summary))
    if summary.abstract:
        return out
    d = engine.get_type(summary.name)
    for section in ("identity", "state"):
        names = [p.name + ("*" if p.derived else "") for p in getattr(d, section)]
        if names:
            out[section] = names
    enums = {p.name: p.enum_values for p in d.identity + d.state if p.enum_values}
    if enums:
        out["enum_values"] = enums
    if d.observations:
        out["observations"] = [p.name for p in d.observations]
    if d.relationships:
        out["relationships"] = {
            r.name: r.target_type or "|".join(r.target_types or []) for r in d.relationships
        }
    if d.spatial:
        out["spatial"] = d.spatial.get("geometry")
    return out


_DEFAULTS = {
    "derived": False,
    "unique": False,
    "streamed": False,
    "abstract": False,
    "temporal": False,
    "pose": False,
}


def _compact(value: Any) -> Any:
    """Drop nulls, empty lists and default-valued flags: the same schema in fewer tokens."""
    if isinstance(value, dict):
        return {
            k: _compact(v)
            for k, v in value.items()
            if v is not None and v != [] and _DEFAULTS.get(k, object()) != v and k != "section"
        }
    if isinstance(value, list):
        return [_compact(v) for v in value]
    return value


def _names(engine: HenosisEngine, types_by_id: dict[str, str]) -> dict[str, str]:
    """identity.name for each id, one batched read per type; types without a name are skipped."""
    by_type: dict[str, list[str]] = {}
    for eid, t in types_by_id.items():
        by_type.setdefault(t, []).append(eid)
    names: dict[str, str] = {}
    for t, ids in by_type.items():
        try:
            found = engine.get_entities(t, ids, fields=["identity.name"])
        except Exception:  # noqa: BLE001 — names are a convenience, never fail the trace
            continue
        names.update({i: e.identity["name"] for i, e in found.items() if e.identity.get("name")})
    return names


def get_type(engine: HenosisEngine, name: str) -> dict[str, Any]:
    def _call() -> dict[str, Any]:
        return _asdict(engine.get_type(name))

    return _safe(_call, tool="get_type", args={"name": name})


def get_type_compact(engine: HenosisEngine, name: str) -> dict[str, Any]:
    """MCP variant of get_type: nulls and default flags dropped (REST keeps the full shape)."""

    def _call() -> dict[str, Any]:
        return _compact(_asdict(engine.get_type(name)))

    return _safe(_call, tool="get_type", args={"name": name})


def get_relationships(
    engine: HenosisEngine,
    entity_id: str,
    relationship: str | None = None,
    direction: str = "outbound",
    target_type: str | None = None,
    filters: dict[str, Any] | None = None,
    fields: list[str] | None = None,
    format: str = "json",
) -> dict[str, Any]:
    def _call() -> dict[str, Any]:
        result = engine.get_relationships(
            entity_id,
            relationship=relationship,
            direction=direction,
            target_type=target_type,
            filters=_parse_filters(filters),
            fields=fields,
        )
        return formats.apply_format(_asdict(result), format)

    return _safe(
        _call,
        tool="get_relationships",
        args={
            "entity_id": entity_id,
            "relationship": relationship,
            "direction": direction,
            "target_type": target_type,
            "filters": filters,
            "fields": fields,
            "format": format,
        },
    )


def traverse(
    engine: HenosisEngine,
    entity_id: str,
    relationship: str,
    max_depth: int = 4,
    max_nodes: int = 60,
    direction: str = "outbound",
    type: str | None = None,
) -> dict[str, Any]:
    """Bounded directed network trace for the Schematic widget."""

    def _call() -> dict[str, Any]:
        result = engine.traverse(
            entity_id,
            relationship,
            max_depth=max_depth,
            max_nodes=max_nodes,
            direction=direction,
            type=type,
        )
        out = _asdict(result)
        names = _names(engine, {n.id: n.entity_type for n in result.nodes})
        for node in out["nodes"]:
            if node["id"] in names:
                node["name"] = names[node["id"]]
        return out

    return _safe(
        _call,
        tool="traverse",
        args={
            "entity_id": entity_id,
            "relationship": relationship,
            "max_depth": max_depth,
            "max_nodes": max_nodes,
            "direction": direction,
            "type": type,
        },
    )


def impact(
    engine: HenosisEngine,
    entity_id: str,
    relationship: str,
    measures: list[str] | None = None,
    max_nodes: int = 500,
) -> dict[str, Any]:
    """What is cut off if one network node goes out of service."""

    def _call() -> dict[str, Any]:
        result = engine.impact(
            entity_id, relationship, measures=measures or (), max_nodes=max_nodes
        )
        return _asdict(result)

    return _safe(
        _call,
        tool="impact",
        args={
            "entity_id": entity_id,
            "relationship": relationship,
            "measures": measures,
            "max_nodes": max_nodes,
        },
    )


def network_graph(
    engine: HenosisEngine,
    relationship: str | None = None,
    type: str | None = None,
    ids: list[str] | None = None,
    max_nodes: int = 2000,
) -> dict[str, Any]:
    """Un-centred "show everything" graph for the Graph/Schematic widgets —
    the induced subgraph over a relationship (or all of them) restricted to a
    type/id set."""

    def _call() -> dict[str, Any]:
        result = engine.network_graph(
            relationship=relationship,
            type=type,
            ids=ids,
            max_nodes=max_nodes,
        )
        return _asdict(result)

    return _safe(
        _call,
        tool="network_graph",
        args={"relationship": relationship, "type": type, "ids": ids, "max_nodes": max_nodes},
    )


def get_observations(
    engine: HenosisEngine,
    entity_id: str,
    property: str,
    from_: str,
    to: str,
    resolution: str | None = None,
    aggregation: str = "mean",
    format: str = "json",
) -> dict[str, Any]:
    def _call() -> dict[str, Any]:
        result = engine.get_observations(
            entity_id,
            property,
            from_=datetime.fromisoformat(from_),
            to=datetime.fromisoformat(to),
            resolution=resolution,
            aggregation=aggregation,
        )
        return formats.apply_format(_asdict(result), format)

    return _safe(
        _call,
        tool="get_observations",
        args={
            "entity_id": entity_id,
            "property": property,
            "from_": from_,
            "to": to,
            "resolution": resolution,
            "aggregation": aggregation,
            "format": format,
        },
    )


def get_latest_observation(engine: HenosisEngine, entity_id: str, property: str) -> dict[str, Any]:
    def _call() -> dict[str, Any]:
        return _asdict(engine.get_latest_observation(entity_id, property))

    return _safe(
        _call,
        tool="get_latest_observation",
        args={"entity_id": entity_id, "property": property},
    )


def get_entity_history(
    engine: HenosisEngine,
    type: str,
    id: str,
    grain: str,
    from_: str,
    to: str,
    fields: list[str] | None = None,
    format: str = "json",
) -> dict[str, Any]:
    def _call() -> dict[str, Any]:
        result = engine.get_entity_history(
            type,
            id,
            grain,
            from_=datetime.fromisoformat(from_),
            to=datetime.fromisoformat(to),
            fields=fields,
        )
        return formats.apply_format(_asdict(result), format)

    return _safe(
        _call,
        tool="get_entity_history",
        args={
            "type": type,
            "id": id,
            "grain": grain,
            "from_": from_,
            "to": to,
            "fields": fields,
            "format": format,
        },
    )


def get_sources(engine: HenosisEngine) -> dict[str, Any]:
    return _safe(engine.get_sources, tool="get_sources", args={})


def list_connections(engine: HenosisEngine) -> dict[str, Any]:
    def _call() -> dict[str, Any]:
        return {"connections": [_asdict(c) for c in engine.list_connections()]}

    return _safe(_call, tool="list_connections", args={})


def test_connection(engine: HenosisEngine, name: str) -> dict[str, Any]:
    def _call() -> dict[str, Any]:
        return _asdict(engine.test_connection(name))

    return _safe(_call, tool="test_connection", args={"name": name})


def list_actions(engine: HenosisEngine, subject_type: str | None = None) -> dict[str, Any]:
    def _call() -> dict[str, Any]:
        return {"actions": [_asdict(a) for a in engine.list_actions(subject_type)]}

    return _safe(_call, tool="list_actions", args={"subject_type": subject_type})


def describe_action(engine: HenosisEngine, name: str) -> dict[str, Any]:
    def _call() -> dict[str, Any]:
        return _asdict(engine.describe_action(name))

    return _safe(_call, tool="describe_action", args={"name": name})


def read_only() -> bool:
    """True when this server refuses actions (a public demo): `henosis serve --read-only`."""
    return os.environ.get("HENOSIS_READ_ONLY", "").lower() in {"1", "true", "yes"}


def perform_action(
    engine: HenosisEngine,
    action: str,
    subject_id: str | None = None,
    params: dict[str, Any] | None = None,
    requested_by: str = "api",
) -> dict[str, Any]:
    if read_only():
        return {
            "error": "ReadOnly",
            "message": f"This henosis server is read-only, so {action!r} was not run. "
            "Actions are disabled on the public demo.",
        }

    def _call() -> dict[str, Any]:
        return _asdict(
            engine.perform_action(action, subject_id, params=params, requested_by=requested_by)
        )

    return _safe(
        _call,
        tool="perform_action",
        args={"action": action, "subject_id": subject_id, "params": params},
    )


def list_action_requests(
    engine: HenosisEngine,
    status: str | None = None,
    subject_id: str | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    def _call() -> dict[str, Any]:
        return {"requests": engine.list_action_requests(status, subject_id, limit)}

    return _safe(
        _call,
        tool="list_action_requests",
        args={"status": status, "subject_id": subject_id, "limit": limit},
    )


def decide_action_request(
    engine: HenosisEngine,
    request_id: str,
    approve: bool,
    decided_by: str = "api",
    note: str | None = None,
) -> dict[str, Any]:
    if read_only():
        return {
            "error": "ReadOnly",
            "message": "This henosis server is read-only, so no action request can be decided.",
        }

    def _call() -> dict[str, Any]:
        return engine.decide_action_request(request_id, approve, decided_by, note)

    return _safe(
        _call,
        tool="decide_action_request",
        args={"request_id": request_id, "approve": approve},
    )


def get_document(
    engine: HenosisEngine,
    entity_id: str,
    document: str,
    type: str | None = None,
) -> dict[str, Any]:
    def _call() -> dict[str, Any]:
        result = engine.get_document(entity_id, document, type=type)
        payload: dict[str, Any] = {
            "entity_id": result.entity_id,
            "document": result.document,
            "media_type": result.media_type,
            "url": result.url,
        }
        if result.content is not None:
            payload["content_bytes"] = len(result.content)
            payload["content_base64"] = base64.b64encode(result.content).decode("ascii")
        return payload

    return _safe(
        _call,
        tool="get_document",
        args={"entity_id": entity_id, "document": document, "type": type},
    )
