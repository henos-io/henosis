"""Dispatches MCP tool calls to `HenosisEngine`, independent of the `mcp`
package — every function here takes plain, JSON-safe parameters and
returns a plain dict, so it's unit-testable with zero `mcp` import (same
fixture pattern as `tests/unit/engine/test_engine.py`). `server.py` is the
only module that knows about MCPServer; it just forwards params here.

Every function catches `HenosisError` (the full catalogue), the two bare
exception types the engine is documented to raise outside that catalogue
(`NotImplementedError` for traverse's inbound direction and other deferred
paths, `ValueError` for a bad `direction`, range-filter operator, or a
malformed `at` string),
and a final bare `Exception` — returning `{"error": ..., "message": ...}`
instead of raising. This is a deliberate system-boundary decision, not
defensive-for-its-own-sake: MCPServer already prevents an uncaught exception
from crashing the process (wraps it in an opaque `ToolError` string), so
this layer's job is giving the calling model a *structured, typed* error
instead of undifferentiated prose. Because errors are returned, not raised,
the MCP transport's `isError` stays False even for a logical failure; the
dict payload is self-describing instead (a plain dict return can't set
`isError` itself).
"""

from __future__ import annotations

import base64
import dataclasses
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

from henosis.engine.engine import HenosisEngine
from henosis.engine.types import EntityFilters, HenosisError
from henosis.serving.mcp import formats, instrumentation


def _safe(
    fn: Callable[[], dict[str, Any]],
    *,
    tool: str | None = None,
    args: dict[str, Any] | None = None,
) -> dict[str, Any]:
    # Single choke point for both error handling and benchmark instrumentation;
    # instrumentation is gated on HENOSIS_BENCH_LOG.
    if not instrumentation.enabled():
        try:
            return fn()
        except (HenosisError, NotImplementedError, ValueError) as e:
            return {"error": type(e).__name__, "message": str(e)}
        except Exception as e:  # boundary catch-all — see module docstring
            return {"error": "InternalError", "message": str(e)}

    instrumentation.begin()
    start = time.perf_counter()
    is_error = False
    try:
        result = fn()
    except (HenosisError, NotImplementedError, ValueError) as e:
        result = {"error": type(e).__name__, "message": str(e)}
        is_error = True
    except Exception as e:  # boundary catch-all — see module docstring
        result = {"error": "InternalError", "message": str(e)}
        is_error = True
    total_ms = (time.perf_counter() - start) * 1000.0
    # engine_ms is split from serialization_ms inside record() via the
    # accumulator that _asdict populates.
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
    # Only a `select` projection populates Entity.computed, and only a derived
    # attribute carries PropertyDetail.derived_from — drop both when null so every
    # other payload stays lean.
    return {
        k: v for k, v in items if not (k in ("computed", "derived_from") and v is None)
    }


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

    return _safe(
        _call, tool="count_entities", args={"type": type, "filters": filters, "at": at}
    )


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
        result = {
            "group_by": group_by,
            "aggregate": aggregate,
            "groups": [_asdict(g) for g in groups],
        }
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


def get_type(engine: HenosisEngine, name: str) -> dict[str, Any]:
    def _call() -> dict[str, Any]:
        return _asdict(engine.get_type(name))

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
        return _asdict(result)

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


# --- get_observations / get_latest_observation -------------------------------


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


# --- get_entity_history (calendar-aligned snapshots, SCD2-versioned only) -----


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


# --- list_connections / test_connection (introspection/ops — REST + explorer
# only, not exposed as MCP tools) ---------------------------------------------


def list_connections(engine: HenosisEngine) -> dict[str, Any]:
    def _call() -> dict[str, Any]:
        return {"connections": [_asdict(c) for c in engine.list_connections()]}

    return _safe(_call, tool="list_connections", args={})


def test_connection(engine: HenosisEngine, name: str) -> dict[str, Any]:
    def _call() -> dict[str, Any]:
        return _asdict(engine.test_connection(name))

    return _safe(_call, tool="test_connection", args={"name": name})


# --- list_actions (declared-action discovery; read-only) ---------------------


def list_actions(
    engine: HenosisEngine, subject_type: str | None = None
) -> dict[str, Any]:
    def _call() -> dict[str, Any]:
        return {
            "actions": [_asdict(a) for a in engine.list_actions(subject_type)]
        }

    return _safe(_call, tool="list_actions", args={"subject_type": subject_type})


def describe_action(engine: HenosisEngine, name: str) -> dict[str, Any]:
    def _call() -> dict[str, Any]:
        return _asdict(engine.describe_action(name))

    return _safe(_call, tool="describe_action", args={"name": name})


# --- perform_action (dispatch a declared action; henosis stores nothing) -----


def perform_action(
    engine: HenosisEngine,
    action: str,
    subject_id: str | None = None,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    def _call() -> dict[str, Any]:
        return _asdict(engine.perform_action(action, subject_id, params=params))

    return _safe(
        _call,
        tool="perform_action",
        args={"action": action, "subject_id": subject_id, "params": params},
    )


# --- get_document ------------------------------------------------------------
# File-shaped bindings return raw bytes, which aren't JSON-safe: this returns the
# metadata plus base64 content and its decoded byte length. Url-shaped bindings
# return the URL as-is.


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
