"""Agent-facing MCP handlers: names accepted wherever ids are, compact results.

REST keeps its own shapes in `handlers`; these wrap the same engine calls for
the MCP tool surface.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from henosis.engine.engine import HenosisEngine
from henosis.engine.types import (
    AmbiguousReference,
    Entity,
    EntityNotFound,
    HenosisError,
    SelectionError,
)
from henosis.ontology import store
from henosis.serving.mcp import formats, handlers

_ALL_TIME = (datetime(1900, 1, 1, tzinfo=UTC), datetime(2100, 1, 1, tzinfo=UTC))
_WINDOW = re.compile(r"^(\d+)\s*([smhdwy])$")
_UNIT = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800, "y": 31536000}
_MAX_POINTS = 500


def _type_of(engine: HenosisEngine, entity_id: str) -> str | None:
    binding = store.resolve_entity_type_by_id_prefix(engine._session.con, entity_id)
    return binding.entity_type_name if binding else None


def _label(e: Entity) -> Any:
    ident = e.identity
    if ident.get("name"):
        return ident["name"]
    for key, v in ident.items():
        if isinstance(v, str) and key.endswith(("_no", "number", "code", "title", "work_order")):
            return v
    return next((v for v in ident.values() if isinstance(v, str)), None)


def _compact(e: Entity, fields: list[str] | None) -> dict[str, Any]:
    row: dict[str, Any] = {"id": e.id, "type": e.type, "name": _label(e)}
    if fields:
        values = {**e.identity, **e.state}
        wanted = values if fields == ["*"] else {f.split(".")[-1] for f in fields}
        row |= {k: v for k, v in values.items() if k in wanted and k != "name"}
        if e.spatial and (fields == ["*"] or any(f.startswith("spatial") for f in fields)):
            row["spatial"] = e.spatial
    row |= e.computed or {}
    return row


def _field_paths(engine: HenosisEngine, fields: list[str]) -> list[str]:
    if fields == ["*"]:
        return ["*"]
    sections, _ = engine.cel_names()
    paths = []
    for f in fields:
        leaf = f.split(".")[-1]
        section = f.split(".")[0] if "." in f else sections.get(leaf)
        paths += [f"{section}.{leaf}"] if section else [f"identity.{leaf}", f"state.{leaf}"]
    return paths


def _with_fields(engine: HenosisEngine, items: list[Entity], fields: list[str]) -> list[Entity]:
    """Re-read the matched entities with the requested fields (derived ones included)."""
    by_type: dict[str, list[str]] = {}
    for e in items:
        by_type.setdefault(e.type, []).append(e.id)
    full: dict[str, Entity] = {}
    paths = _field_paths(engine, fields)
    for t, ids in by_type.items():
        try:
            full |= engine.get_entities(t, ids, fields=paths + ["identity.name"])
        except Exception:  # noqa: BLE001 — a field not on this type: keep the stub
            continue
    out = []
    for e in items:
        f = full.get(e.id)
        out.append(
            Entity(
                type=e.type,
                id=e.id,
                identity={**e.identity, **(f.identity if f else {})},
                state={**e.state, **(f.state if f else {})},
                spatial=(f.spatial if f else None) or e.spatial,
                computed=e.computed,
            )
        )
    return out


def _resolve_in(engine: HenosisEngine, ref: str, types: list[str] | None) -> str:
    """resolve_ref, limited to `types` when given: a name shared with another type
    is not ambiguous once the caller has said which type it means."""
    if not types:
        return engine.resolve_ref(ref)
    if len(types) == 1:
        return engine.resolve_ref(ref, type=types[0])
    hits: list[str] = []
    last: HenosisError | None = None
    for t in types:
        try:
            hits.append(engine.resolve_ref(ref, type=t))
        except HenosisError as ex:
            last = ex
    if len(hits) == 1:
        return hits[0]
    if hits:
        raise AmbiguousReference(f"{ref!r} matches several entities: {', '.join(hits)}")
    raise last or EntityNotFound(f"no entity named {ref!r}")


def find(
    engine: HenosisEngine,
    expression: str | None = None,
    names: list[str] | None = None,
    text: str | None = None,
    types: list[str] | None = None,
    project: dict[str, str] | None = None,
    order_by: str | None = None,
    descending: bool = False,
    limit: int = 50,
    fields: list[str] | None = None,
    count_only: bool = False,
    format: str = "json",
) -> dict[str, Any]:
    def _call() -> dict[str, Any]:
        clauses: list[str] = []
        scan = list(types) if types else None
        if names:
            ids = [_resolve_in(engine, n, scan) for n in names]
            clauses.append("entity.id in [" + ", ".join(json.dumps(i) for i in ids) + "]")
            if scan is None:
                scan = sorted({t for i in ids if (t := _type_of(engine, i))})
        if text:
            clauses.append(f"search(entity, {json.dumps(text)})")
        if expression:
            clauses.append(f"({expression})")
        if not clauses:
            raise SelectionError("give an expression, names or text")
        expr = " && ".join(clauses)
        if count_only:
            groups = engine.aggregate(expr, group_by="entity.type", types=scan)
            return {
                "count": sum(g.count for g in groups),
                "by_type": {g.key: g.count for g in groups},
            }
        result = engine.select(
            expr, types=scan, limit=limit, project=project, order_by=order_by, descending=descending
        )
        items = _with_fields(engine, result.items, fields) if fields else result.items
        out: dict[str, Any] = {"items": [_compact(e, fields) for e in items]}
        if len(items) >= limit and order_by is None:
            out["note"] = (
                f"limit {limit} reached, more may match: narrow the expression, raise limit, "
                "or use count_only"
            )
        return formats.apply_format(out, format)

    return handlers._safe(_call, tool="find", args={"expression": expression, "names": names})


def _window(window: str | None, from_: str | None, to: str | None) -> tuple[datetime, datetime]:
    if from_ or to:
        frm = datetime.fromisoformat(from_) if from_ else _ALL_TIME[0]
        end = datetime.fromisoformat(to) if to else datetime.now(UTC)
        return frm, end
    if not window or window == "all":
        return _ALL_TIME
    m = _WINDOW.match(window.strip().lower())
    if not m:
        raise SelectionError(f"window must be like '30d', '6m'... or 'all', got {window!r}")
    now = datetime.now(UTC)
    return now - timedelta(seconds=int(m.group(1)) * _UNIT[m.group(2)]), now


def observations(
    engine: HenosisEngine,
    entities: list[str],
    property: str,
    mode: str = "latest",
    window: str | None = None,
    from_: str | None = None,
    to: str | None = None,
    resolution: str | None = None,
    aggregation: str = "mean",
    format: str = "json",
) -> dict[str, Any]:
    def _call() -> dict[str, Any]:
        ids = [engine.resolve_ref(r) for r in entities]
        names = handlers._names(engine, {i: t for i in ids if (t := _type_of(engine, i))})
        if mode == "latest":
            found = engine.get_latest_observations(ids, property)
            rows = [
                {
                    "id": i,
                    "name": names.get(i),
                    "at": found[i].at if i in found else None,
                    "value": found[i].value if i in found else None,
                }
                for i in ids
            ]
            return formats.apply_format({"property": property, "items": rows}, format)
        if mode != "series":
            raise SelectionError("mode is 'latest' or 'series'")
        frm, end = _window(window, from_, to)
        series = []
        for i in ids:
            pts = engine.get_observations(i, property, frm, end, resolution, aggregation).points
            entry: dict[str, Any] = {"id": i, "name": names.get(i), "count": len(pts)}
            if pts:
                vals = [float(p.value) for p in pts if isinstance(p.value, (int, float))]
                if vals:
                    entry |= {
                        "min": min(vals),
                        "max": max(vals),
                        "mean": sum(vals) / len(vals),
                        "first": [pts[0].at, pts[0].value],
                        "last": [pts[-1].at, pts[-1].value],
                    }
                if len(pts) <= _MAX_POINTS:
                    entry["points"] = [[p.at, p.value] for p in pts]
                else:
                    entry["note"] = (
                        f"{len(pts)} points: summary only; set resolution (e.g. '1d') for points"
                    )
            series.append(entry)
        return {"property": property, "from": frm, "to": end, "series": series}

    return handlers._safe(
        _call, tool="observations", args={"entities": entities, "property": property}
    )


def traverse(
    engine: HenosisEngine,
    start: str,
    relationship: str,
    direction: str = "outbound",
    max_depth: int = 5,
    outage: bool = False,
    measures: list[str] | None = None,
) -> dict[str, Any]:
    def _call() -> dict[str, Any]:
        start_id = engine.resolve_ref(start)
        if outage:
            return handlers.impact(engine, start_id, relationship, measures)
        return handlers.traverse(engine, start_id, relationship, max_depth, 200, direction, None)

    return handlers._safe(
        _call, tool="traverse", args={"start": start, "relationship": relationship}
    )


def get_document(engine: HenosisEngine, entity: str, document: str) -> dict[str, Any]:
    def _call() -> dict[str, Any]:
        return handlers.get_document(engine, engine.resolve_ref(entity), document)

    return handlers._safe(_call, tool="get_document", args={"entity": entity, "document": document})


def actions(
    engine: HenosisEngine,
    view: str = "list",
    subject_type: str | None = None,
    status: str | None = None,
    subject: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    def _call() -> dict[str, Any]:
        if view == "requests":
            subject_id = engine.resolve_ref(subject) if subject else None
            return handlers.list_action_requests(engine, status, subject_id, limit)
        return handlers.list_actions(engine, subject_type)

    return handlers._safe(_call, tool="actions", args={"view": view})


def perform_action(
    engine: HenosisEngine,
    action: str,
    subject: str | None = None,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    def _call() -> dict[str, Any]:
        subject_id = engine.resolve_ref(subject) if subject else None
        return handlers.perform_action(engine, action, subject_id, params, requested_by="agent")

    return handlers._safe(_call, tool="perform_action", args={"action": action, "subject": subject})
