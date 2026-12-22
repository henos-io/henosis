"""CEL-based entity selection.

Evaluates a Common Expression Language string against the ontology to select a
subset of entities — the same contract the Canvas filter panel builds visually
and an MCP agent emits as a string.

Two phases:
  1. Narrow which EntityTypes to scan (from `entity.type == '...'` literals, a
     caller-supplied `types`, or all non-abstract types), and lift top-level
     string equality and IN predicates to source-side `list_entities` filters
     so the source does the filtering.
  2. Evaluate the full expression per candidate over that narrowed set —
     attribute checks plus the domain functions has_obs/latest/avg/related — up
     to `limit`.

CEL's `&&` short-circuits, so a cheap attribute clause placed before an
observation clause gates the per-entity observation call.

All CEL-library interaction is isolated here.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

import cel
from cel import Context

from henosis.engine import geo
from henosis.engine.types import (
    Entity,
    EntityFilters,
    EntityGroup,
    EntityNotFound,
    FieldNotSupported,
    HenosisError,
    SelectionError,
)

if TYPE_CHECKING:
    from henosis.engine.engine import HenosisEngine

_TYPE_LITERAL_RE = re.compile(r"entity\.type\s*==\s*['\"]([A-Za-z][A-Za-z0-9]*)['\"]")
_STR_EQ_RE = re.compile(r"entity\.(identity|state)\.([a-z_][a-z0-9_]*)\s*==\s*'([^']*)'")
_STR_IN_RE = re.compile(r"entity\.(identity|state)\.([a-z_][a-z0-9_]*)\s+in\s+\[([^\]]*)\]")
_NEGATION_RE = re.compile(r"!(?!=)")
_SIMPLE_FIELD_RE = re.compile(r"^(?:entity\.(?:identity|state)\.)?[a-z_][a-z0-9_]*$")


def _simple_field_ref(cel_expr: str) -> str | None:
    """The field reference an ORDER BY / GROUP BY can push, or None. Strips an
    `entity.` prefix so the engine gets a path (`identity.x`) or bare leaf (`x`)
    to resolve against the source binding."""
    s = cel_expr.strip()
    if not _SIMPLE_FIELD_RE.match(s):
        return None
    return s[len("entity.") :] if s.startswith("entity.") else s


def _fully_pushable(expression: str) -> bool:
    """True when a selection is ENTIRELY expressible as source-side filters — a
    conjunction of only `entity.type == 'X'` and the string equality/IN predicates
    `_extract_pushdown_filters` lifts. Then every matched row is already the
    source's job, so a pushed ORDER BY+LIMIT / GROUP BY can't drop a row a later
    per-entity CEL predicate would have excluded (which would corrupt a top-N or a
    count). Anything left over — `||`, negation, ranges, observation/related calls
    — is NOT fully pushable, and the caller keeps the fetch-and-compute path."""
    if "||" in expression or _NEGATION_RE.search(expression):
        return False
    residual = _TYPE_LITERAL_RE.sub("", expression)
    residual = _STR_EQ_RE.sub("", residual)
    residual = _STR_IN_RE.sub("", residual)
    residual = residual.replace("&&", " ")
    residual = re.sub(r"[()\s]", "", residual)
    return residual == ""


def _entity_field_value(entity: Entity, ref: str) -> Any:
    """The value of a bare sourced field on an entity stub, for the cross-type
    merge sort of a pushed `order_by` (each type returns its own ranked top-N)."""
    leaf = ref.split(".")[-1]
    if leaf in entity.identity:
        return entity.identity[leaf]
    if leaf in entity.state:
        return entity.state[leaf]
    return _UNRANKED


_WINDOW_RE = re.compile(r"^(\d+)([smhdw])$")
_WINDOW_UNIT = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days", "w": "weeks"}

DEFAULT_LIMIT = 10000
_SCAN_PAGE = 1000
_RANK_PAGE = 10000  # ranking reads every match, so fewer, larger batched reads


def _extract_pushdown_filters(expression: str) -> EntityFilters | None:
    """Best-effort: lift top-level string equality / IN predicates to
    source-side `EntityFilters`, so the source filters the rows instead of us
    scanning them all. An OPTIMISATION — the full CEL eval re-verifies, so this
    must never *exclude* a real match: only semantically-identical string
    equality/IN, and only for a pure conjunction (no `||`, no negation)."""
    if "||" in expression or _NEGATION_RE.search(expression):
        return None
    props: dict[str, Any] = {}
    for section, field, value in _STR_EQ_RE.findall(expression):
        props[f"{section}.{field}"] = value
    for section, field, body in _STR_IN_RE.findall(expression):
        values = [v.strip().strip("'\"") for v in body.split(",") if v.strip()]
        if values:
            props[f"{section}.{field}"] = values
    return EntityFilters(properties=props) if props else None


def _window_to_timedelta(window: str) -> timedelta:
    m = _WINDOW_RE.fullmatch(window)
    if not m:
        raise SelectionError(f"invalid observation window {window!r} (expected e.g. '30d')")
    return timedelta(**{_WINDOW_UNIT[m.group(2)]: int(m.group(1))})


_LATEST_REF_RE = re.compile(r"\b(?:latest|has_obs)\(\s*entity\s*,\s*['\"]([^'\"]+)['\"]\s*\)")


def _latest_props(*exprs: str | None) -> set[str]:
    """Observation properties read by `latest`/`has_obs` in these CEL expressions."""
    return {m for e in exprs if e for m in _LATEST_REF_RE.findall(e)}


_WINDOW_REF_RE = re.compile(
    r"\b(?:avg|min|max|sum|count)\(\s*entity\s*,\s*['\"]([^'\"]+)['\"]\s*,\s*['\"]([^'\"]+)['\"]\s*\)"
)


def _window_refs(*exprs: str | None) -> set[tuple[str, str]]:
    """(property, window) pairs read by the windowed aggregates in these CEL expressions."""
    return {m for e in exprs if e for m in _WINDOW_REF_RE.findall(e)}


_DERIVED_REF_RE = re.compile(r"\bderived\(\s*entity\s*,\s*['\"]([^'\"]+)['\"]\s*\)")


def _derived_props(*exprs: str | None) -> set[str]:
    """Derived state properties read by `derived` in these CEL expressions."""
    return {m for e in exprs if e for m in _DERIVED_REF_RE.findall(e)}


_RELATED_REF_RE = re.compile(
    r"\brelated\(\s*entity\s*,\s*['\"]([^'\"]+)['\"]\s*(?:,\s*['\"]outbound['\"]\s*)?\)"
)


def _related_names(*exprs: str | None) -> set[str]:
    """Relationships followed outbound by `related` in these CEL expressions."""
    return {m for e in exprs if e for m in _RELATED_REF_RE.findall(e)}


_GEO_REF_RE = re.compile(r"\b(?:distance_km|near|within)\(")
_GEO_ID_RE = re.compile(r"\b(?:distance_km|near|within)\(\s*entity\s*,\s*['\"]([^'\"]+)['\"]")


_RESERVED = {"type", "id", "identity", "state", "spatial", "computed"}
_ENTITY_DOT = re.compile(r"\bentity\.(\w+)\b(?!\s*\()")
_SECTION_DOT = re.compile(r"\bentity\.(identity|state)\.(\w+)\b")


def _fold_case(name: str, known: set[str]) -> str:
    """The declared spelling of `name` when it differs only by case and is unambiguous."""
    if name in known:
        return name
    hits = [k for k in known if k.lower() == name.lower()]
    return hits[0] if len(hits) == 1 else name


_RELATED_CMP = re.compile(r"related\(entity,\s*'(\w+)'\)((?:\.\w+)*)\s*(==|!=)\s*(['\"])(.+?)\4")
_NAME_IN_RELATED = re.compile(r"(['\"])([^'\":]+)\1\s+in\s+related\(entity,\s*'(\w+)'\)")


def _rewrite_related_compares(engine: HenosisEngine, expr: str, rels: set[str]) -> str:
    """related(entity,'well').name == 'Corvel 022' (or entity.well.field == 'X') becomes a
    membership test on resolved ids, so comparing a relationship to a name just works."""

    def cmp(m: re.Match[str]) -> str:
        hops = [m.group(1)] + [h for h in m.group(2).split(".") if h and h not in ("name", "id")]
        if any(h not in rels for h in hops):
            return m.group(0)
        try:
            target = engine.resolve_ref(m.group(5))
        except HenosisError:
            return m.group(0)
        source = (
            f"related(entity,'{hops[0]}')"
            if len(hops) == 1
            else "path(entity," + ",".join(f"'{h}'" for h in hops) + ")"
        )
        test = f"('{target}' in {source})"
        return test if m.group(3) == "==" else f"!{test}"

    def member(m: re.Match[str]) -> str:
        try:
            return f"'{engine.resolve_ref(m.group(2))}' in related(entity,'{m.group(3)}')"
        except HenosisError:
            return m.group(0)

    return _NAME_IN_RELATED.sub(member, _RELATED_CMP.sub(cmp, expr))


def normalise_expression(engine: HenosisEngine, expr: str | None) -> str | None:
    """Accept the shorthands agents write: entity.name (no section),
    entity.<relationship> / entity.relationships.<rel> for related(), and an
    entity name where a location function wants an id."""
    if not expr:
        return expr
    sections, rels = engine.cel_names()
    expr = re.sub(r"\bentity\.relationships\.(\w+)", r"related(entity,'\1')", expr)

    known = set(sections) | rels
    expr = _SECTION_DOT.sub(lambda m: f"entity.{m.group(1)}.{_fold_case(m.group(2), known)}", expr)

    def sub(m: re.Match[str]) -> str:
        name = m.group(1)
        if name in _RESERVED:
            return m.group(0)
        name = _fold_case(name, known)
        if sections.get(name):
            return f"entity.{sections[name]}.{name}"
        if name in rels and name not in sections:
            return f"related(entity,'{name}')"
        return m.group(0)

    expr = _ENTITY_DOT.sub(sub, expr)
    expr = _rewrite_related_compares(engine, expr, rels)
    resolved: dict[str, str] = {}
    for ref in set(_GEO_ID_RE.findall(expr)):
        try:
            engine.get_geometry(ref)
        except HenosisError:
            try:
                resolved[ref] = engine.resolve_ref(ref)
            except HenosisError:
                continue

    def swap(m: re.Match[str]) -> str:
        ref = m.group(1)
        if ref not in resolved:
            return m.group(0)
        start, end = m.span(1)
        whole = m.group(0)
        return whole[: start - m.start()] + resolved[ref] + whole[end - m.start() :]

    # only the location-function argument: the same name elsewhere is a value
    return _GEO_ID_RE.sub(swap, expr)


def _check_geo_refs(engine: HenosisEngine, *exprs: str | None) -> None:
    """Fail once, up front, on a reference id that has no location (not once per entity)."""
    for ref in {m for e in exprs if e for m in _GEO_ID_RE.findall(e)}:
        try:
            engine.get_geometry(ref)
        except HenosisError as ex:
            raise SelectionError(f"can't locate {ref!r}: {ex}") from ex


def _scan_fields(*exprs: str | None) -> list[str] | None:
    """All sourced fields (with location) when a location function is used, else the default."""
    return ["*"] if any(e and _GEO_REF_RE.search(e) for e in exprs) else None


def _batches(items: Iterator[Entity], size: int) -> Iterator[list[Entity]]:
    batch: list[Entity] = []
    for item in items:
        batch.append(item)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch


def _build_functions(
    engine: HenosisEngine,
) -> tuple[dict[str, Any], Callable[..., None]]:
    """henosis's domain CEL functions. Observation aggregates reuse the engine's
    own observation path. `has_obs` guards no-data entities: a no-data aggregate
    can't return a comparable value (CEL raises on NaN/null comparison), so the
    RQB formatter injects `has_obs(entity, prop) &&` before every aggregate and
    the aggregate is only reached when data exists.

    Per-select memoization: within ONE select_entities call an entity's
    observation/relationship reads are read-consistent, so each raw engine fetch
    is cached and reused. This matters because the injected `has_obs(entity,prop)
    && <aggregate>` makes a projected aggregate column otherwise cost TWO
    identical get_latest_observation calls per entity (the guard, then the value)
    — plus any repeated reference (e.g. avg and max over the same window). The
    caches are local to this call (functions are rebuilt per select), so there is
    no stale cross-call data. This cuts the per-entity query *count*; it does not
    collapse the candidate set on its own: the returned `prefetch(entities, props)`
    warms the latest, related and window caches for a whole page in one engine read per
    property or relationship (`get_latest_observations`, `get_related_ids`), so
    `latest`/`has_obs`/`related` then hit the cache."""
    _NO_DATA = object()
    _latest_cache: dict[tuple[str, str], Any] = {}
    _window_cache: dict[tuple[str, str, str], dict[str, float] | None] = {}
    _now = datetime.now(UTC)

    def _window_stats(entities: list[str], prop: str, window: str) -> None:
        start = _now - _window_to_timedelta(window)
        try:
            found = engine.get_window_stats(entities, prop, start, _now)
        except HenosisError:
            found = {}
        for eid in entities:
            _window_cache[(eid, prop, window)] = found.get(eid)

    _related_cache: dict[tuple[str, str, str], list[str]] = {}
    _derived_cache: dict[tuple[str, str, str], Any] = {}

    def _latest_obs(eid: str, prop: str) -> Any:
        """Cached get_latest_observation → the ObservationResult, or _NO_DATA.
        Both has_obs and latest read through here, so the guard+value pair is one
        query, and a known-missing (entity,prop) is never re-queried."""
        key = (eid, prop)
        if key in _latest_cache:
            return _latest_cache[key]
        try:
            result: Any = engine.get_latest_observation(eid, prop)
        except HenosisError:
            result = _NO_DATA
        _latest_cache[key] = result
        return result

    def prefetch(
        entities: list[Entity],
        props: set[str],
        rels: set[str],
        derived_props: set[str],
        windows: set[tuple[str, str]] = frozenset(),  # type: ignore[assignment]
    ) -> None:
        for prop, window in windows:
            todo = [e.id for e in entities if (e.id, prop, window) not in _window_cache]
            if todo:
                _window_stats(todo, prop, window)
        by_type: dict[str, list[str]] = {}
        for e in entities:
            by_type.setdefault(e.type, []).append(e.id)
        for prop in derived_props:
            for type_name, type_ids in by_type.items():
                todo = [i for i in type_ids if (type_name, i, prop) not in _derived_cache]
                if not todo:
                    continue
                try:
                    ents = engine.get_entities(type_name, todo, fields=[f"state.{prop}"])
                except HenosisError:
                    continue
                for eid, ent in ents.items():
                    _derived_cache[(type_name, eid, prop)] = ent.state.get(prop)
        for rel in rels:
            todo = [e.id for e in entities if (e.id, rel, "outbound") not in _related_cache]
            if not todo:
                continue
            try:
                links = engine.get_related_ids(todo, rel)
            except HenosisError:
                continue
            for eid, ids in links.items():
                _related_cache[(eid, rel, "outbound")] = ids
        for prop in props:
            ids = [e.id for e in entities if (e.id, prop) not in _latest_cache]
            if not ids:
                continue
            try:
                found = engine.get_latest_observations(ids, prop)
            except HenosisError:
                continue
            for eid in ids:
                _latest_cache[(eid, prop)] = found.get(eid, _NO_DATA)

    def has_obs(entity: dict[str, Any], prop: str) -> bool:
        return _latest_obs(entity["id"], prop) is not _NO_DATA

    def latest(entity: dict[str, Any], prop: str) -> float | None:
        obs = _latest_obs(entity["id"], prop)
        return None if obs is _NO_DATA else float(obs.value)

    def _windowed(agg: str) -> Any:
        def fn(entity: dict[str, Any], prop: str, window: str) -> float:
            key = (entity["id"], prop, window)
            if key not in _window_cache:
                _window_stats([entity["id"]], prop, window)
            stats = _window_cache[key]
            return stats[agg] if stats else 0.0

        return fn

    def search(entity: dict[str, Any], text: str) -> bool:
        needle = text.lower()
        return any(
            isinstance(v, str) and needle in v.lower() for v in entity.get("identity", {}).values()
        )

    def related(
        entity: dict[str, Any], relationship: str, direction: str = "outbound"
    ) -> list[str]:
        key = (entity["id"], relationship, direction)
        if key in _related_cache:
            return _related_cache[key]
        try:
            result = engine.get_relationships(
                entity["id"], relationship=relationship, direction=direction
            )
            ids = [item.target.id for item in result.items]
        except HenosisError:
            ids = []
        _related_cache[key] = ids
        return ids

    def path(entity: dict[str, Any], *relationships: str) -> list[str]:
        """Ids reached by following relationships in order: path(entity,'well','field')."""
        ids = [entity["id"]]
        for rel in relationships:
            ids = list(dict.fromkeys(t for i in ids for t in related({"id": i}, rel)))
        return ids

    _geom_cache: dict[str, Any] = {}
    _geographic: dict[str, bool] = {}

    def _own_geom(entity: dict[str, Any]) -> dict[str, Any] | None:
        eid = entity["id"]
        if eid not in _geom_cache:
            t = entity["type"]
            if t not in _geographic:
                _geographic[t] = engine.is_geographic(t)
            raw = (entity.get("spatial") or {}).get("geometry")
            _geom_cache[eid] = geo.parse(raw) if _geographic[t] else None
        return _geom_cache[eid]

    def _ref_geom(ref_id: str) -> dict[str, Any]:
        key = f"ref:{ref_id}"
        if key not in _geom_cache:
            try:
                _geom_cache[key] = engine.get_geometry(ref_id)
            except HenosisError as ex:
                raise SelectionError(f"can't locate {ref_id!r}: {ex}") from ex
        return _geom_cache[key]

    def distance_km(entity: dict[str, Any], *args: Any) -> float:
        """distance_km(entity, 'id') or distance_km(entity, lon, lat)."""
        own = _own_geom(entity)
        if own is None:
            raise EntityNotFound(f"{entity['id']!r} has no geographic location")
        if len(args) == 1 and isinstance(args[0], str):
            return geo.geometry_distance_km(own, _ref_geom(args[0]))
        if len(args) == 2:
            return geo.distance_km((float(args[0]), float(args[1])), own)
        raise SelectionError("distance_km takes (entity, 'id') or (entity, lon, lat)")

    def near(entity: dict[str, Any], *args: Any) -> bool:
        """near(entity, 'id', km) or near(entity, lon, lat, km)."""
        if len(args) not in (2, 3):
            raise SelectionError("near takes (entity, 'id', km) or (entity, lon, lat, km)")
        if _own_geom(entity) is None:
            return False
        return distance_km(entity, *args[:-1]) <= float(args[-1])

    def within(entity: dict[str, Any], *args: Any) -> bool:
        """within(entity, 'area id') or within(entity, west, south, east, north)."""
        own = _own_geom(entity)
        if len(args) == 1 and isinstance(args[0], str):
            area = _ref_geom(args[0])
            return own is not None and geo.within_polygon(own, area)
        if len(args) == 4:
            return own is not None and geo.within_bbox(own, *(float(a) for a in args))
        raise SelectionError(
            "within takes (entity, 'area id') or (entity, west, south, east, north)"
        )

    def derived(entity: dict[str, Any], prop: str) -> Any:
        key = (entity["type"], entity["id"], prop)
        if key in _derived_cache:
            return _derived_cache[key]
        try:
            ent = engine.get_entity(entity["type"], entity["id"], fields=[f"state.{prop}"])
            value = ent.state.get(prop)
        except HenosisError:
            value = None
        _derived_cache[key] = value
        return value

    return {
        "has_obs": has_obs,
        "latest": latest,
        "derived": derived,
        "avg": _windowed("avg"),
        "min": _windowed("min"),
        "max": _windowed("max"),
        "sum": _windowed("sum"),
        "count": _windowed("count"),
        "search": search,
        "related": related,
        "path": path,
        "distance_km": distance_km,
        "near": near,
        "within": within,
    }, prefetch


def _cel_value(v: Any) -> Any:
    """Coerce a source value into something the CEL runtime can bind. The Rust
    `cel` bindings map `datetime` → Timestamp but reject a bare `date` (raising
    "Failed to convert Python object of type date to Value"), which would fail
    `select`/`aggregate` for any entity carrying a `date`-typed field (e.g.
    TPC-H Order.order_date). Widen a bare date to midnight; datetime, a `date`
    subclass, is already accepted and left untouched."""
    if isinstance(v, date) and not isinstance(v, datetime):
        return datetime(v.year, v.month, v.day)
    return v


def _activation(e: Entity) -> dict[str, Any]:
    flat = {k: _cel_value(v) for k, v in {**e.identity, **e.state}.items() if k not in _RESERVED}
    return {
        **flat,
        "type": e.type,
        "id": e.id,
        "identity": {k: _cel_value(v) for k, v in e.identity.items()},
        "state": {k: _cel_value(v) for k, v in e.state.items()},
        "spatial": e.spatial or {},
    }


_UNRANKED = object()


def _sort_key(value: Any, descending: bool) -> tuple[int, Any]:
    """Order key that (a) always pushes unrankable values last, and (b) keeps
    numeric ordering total. `(rank_bucket, comparable)`: bucket 1 = unrankable
    (sorts after bucket 0 in ascending order; the caller does not reverse the
    bucket). For descending we negate numeric values so a single `sorted(...)`
    with no `reverse=` keeps unranked last."""
    if value is _UNRANKED or value is None:
        return (1, 0)
    if isinstance(value, bool):
        value = int(value)
    if isinstance(value, (int, float)):
        return (0, -value if descending else value)
    return (0, value)


def _compile_projection(
    project: dict[str, str] | None, order_by: str | None
) -> tuple[dict[str, Any], Any, bool]:
    """Compile the projection expressions and resolve `order_by`. Returns
    (compiled_projection, order_program_or_None, order_is_projection_key).
    `order_by` may name a projection column (reuse its computed value) or be its
    own scalar CEL expression."""
    compiled: dict[str, Any] = {}
    for name, expr in (project or {}).items():
        try:
            compiled[name] = cel.compile(expr)
        except Exception as ex:  # noqa: BLE001 — CEL lib parse-error type
            raise SelectionError(f"invalid projection expression for {name!r}: {ex}") from ex
    if order_by is None:
        return compiled, None, False
    if project and order_by in project:
        return compiled, None, True
    try:
        return compiled, cel.compile(order_by), False
    except Exception as ex:  # noqa: BLE001
        raise SelectionError(f"invalid order_by expression: {ex}") from ex


def _select_ranked_in_source(
    engine: HenosisEngine,
    program: Any,
    types: list[str],
    limit: int,
    proj_programs: dict[str, Any] | None,
    functions: dict[str, Any],
    pushdown: EntityFilters | None,
    order_ref: str,
    descending: bool,
) -> list[Entity]:
    """The pushed-ORDER-BY select: fetch each type's own top-`limit` ordered rows
    (server-side), merge across types, truncate. Raises FieldNotSupported (from
    list_entities) if `order_ref` isn't a bare source column on some type, so the
    caller can fall back to the scan-and-rank path."""
    collected: list[tuple[Any, Entity]] = []
    for type_name in types:
        items = engine.list_entities(
            type_name, filters=pushdown, order_by=order_ref, descending=descending, limit=limit
        ).items
        for entity in items:
            ctx = Context(variables={"entity": _activation(entity)}, functions=functions)
            try:
                if not bool(program.execute(ctx)):
                    continue
            except Exception:  # noqa: BLE001 — a non-matching row is simply excluded
                continue
            if proj_programs:
                computed = _evaluate_projection(proj_programs, ctx)
                entity = dataclasses.replace(entity, computed=computed)
            collected.append((_entity_field_value(entity, order_ref), entity))
    collected.sort(key=lambda pair: _sort_key(pair[0], descending))
    return [e for _, e in collected[:limit]]


def _scan(
    engine: HenosisEngine,
    type_name: str,
    pushdown: Any,
    page: int,
    fields: list[str] | None = None,
) -> Iterator[Entity]:
    """Every source row for a type, a page at a time, so a caller can stop as soon as it has enough.
    A type whose source can't be read yields nothing, as before."""
    offset = 0
    while True:
        try:
            items = engine.list_entities(
                type_name, filters=pushdown, fields=fields, limit=page, offset=offset
            ).items
        except HenosisError:
            return
        yield from items
        if len(items) < page:
            return
        offset += page


def select_entities(
    engine: HenosisEngine,
    expression: str,
    types: list[str] | None = None,
    limit: int = DEFAULT_LIMIT,
    *,
    project: dict[str, str] | None = None,
    order_by: str | None = None,
    descending: bool = False,
) -> list[Entity]:
    """Evaluate a CEL selection expression → matching entity stubs, optionally
    projecting computed columns and ranking by one of them.

    Attribute/type predicates are pushed to the source (`list_entities` filters)
    so a plain attribute filter scans nothing extra — the source returns the
    matches. Observation/`related` predicates are then evaluated per entity over
    that (already-narrowed) set.

    `project` maps a column name to a scalar CEL expression evaluated per matched
    entity (same functions as the filter: `latest`, `avg`, `size(related(...))`,
    …); results land in each stub's `.computed`. `order_by` is a projection
    column name or its own scalar CEL expression; `descending` reverses it.
    Entities whose order value is missing/errors sort last.

    `limit` bounds the matches, never the rows scanned: sources are read a page at a
    time until `limit` entities match (or the source runs out), so a predicate the
    source can't evaluate (an id, a range, `related`) never hides a later match.
    Ranking needs the whole matched set, so with `order_by` the scan runs to the end
    and `limit` truncates the ranked output.

    `types` narrows which EntityTypes are scanned (the frontend derives it from
    the query builder; agents may omit it). When omitted, candidate types are
    inferred from `entity.type == '...'` literals, else every non-abstract type.
    """
    expression = normalise_expression(engine, expression) or expression
    order_by = normalise_expression(engine, order_by)
    if project:
        project = {k: normalise_expression(engine, v) or v for k, v in project.items()}
    try:
        program = cel.compile(expression)
    except Exception as ex:  # noqa: BLE001 — the CEL lib raises its own parse-error type
        raise SelectionError(f"invalid selection expression: {ex}") from ex

    proj_programs, order_program, order_is_key = _compile_projection(project, order_by)

    if types is None:
        inferred = sorted(set(_TYPE_LITERAL_RE.findall(expression)))
        types = inferred or [t.name for t in engine.list_types() if not t.abstract]

    ranking = order_by is not None
    # A fully pushed selection's rows are already the matches: one page of `limit`.
    if ranking:
        page = max(limit, _RANK_PAGE)
    elif _fully_pushable(expression):
        page = limit
    else:
        page = max(limit, _SCAN_PAGE)

    pushdown = _extract_pushdown_filters(expression)
    functions, prefetch = _build_functions(engine)
    props = _latest_props(expression, order_by, *(project or {}).values())
    rels = _related_names(expression, order_by, *(project or {}).values())
    derived_props = _derived_props(expression, order_by, *(project or {}).values())
    windows = _window_refs(expression, order_by, *(project or {}).values())
    fields = _scan_fields(expression, order_by, *(project or {}).values())
    _check_geo_refs(engine, expression, order_by, *(project or {}).values())

    order_ref = _simple_field_ref(order_by) if order_by is not None else None
    if (
        order_ref is not None
        and (project is None or order_by not in project)
        and _fully_pushable(expression)
    ):
        try:
            return _select_ranked_in_source(
                engine,
                program,
                types,
                limit,
                proj_programs,
                functions,
                pushdown,
                order_ref,
                descending,
            )
        except FieldNotSupported:
            pass

    results: list[tuple[Any, Entity]] = []
    first_error: tuple[str, str] | None = None
    for type_name in types:
        for batch in _batches(_scan(engine, type_name, pushdown, page, fields), page):
            if props or rels or derived_props or windows:
                prefetch(batch, props, rels, derived_props, windows)
            for entity in batch:
                ctx = Context(variables={"entity": _activation(entity)}, functions=functions)
                try:
                    matched = bool(program.execute(ctx))
                except Exception as ex:  # noqa: BLE001 — CEL raises on a missing key / no-data
                    if first_error is None:
                        first_error = (entity.id, str(ex))
                    continue
                if not matched:
                    continue
                computed = _evaluate_projection(proj_programs, ctx) if proj_programs else None
                if computed is not None:
                    entity = dataclasses.replace(entity, computed=computed)
                order_value = _resolve_order_value(
                    order_program, order_is_key, order_by, computed, ctx
                )
                results.append((order_value, entity))
                if not ranking and len(results) >= limit:
                    return [e for _, e in results]

    if not results and first_error is not None:
        eid, msg = first_error
        raise SelectionError(
            f"selection expression failed to evaluate (e.g. {eid!r}): {msg} — related() "
            f"returns ids: test 'well:1' in related(entity,'well') or entity.well == 'Name'; "
            f"a maybe-missing field needs a guard: has(entity.state.x)"
        )

    if ranking:
        results.sort(key=lambda pair: _sort_key(pair[0], descending))
        results = results[:limit]
    return [e for _, e in results]


_MAX_GROUPS = 200
_AGGREGATES: dict[str, Callable[[list[float]], float]] = {
    "sum": lambda xs: float(sum(xs)),
    "avg": lambda xs: float(sum(xs) / len(xs)),
    "min": lambda xs: float(min(xs)),
    "max": lambda xs: float(max(xs)),
}


def _aggregate_counted_in_source(
    engine: HenosisEngine,
    types: list[str],
    pushdown: EntityFilters | None,
    group_ref: str,
    group_by: str,
) -> list[EntityGroup]:
    """The pushed count-by-group aggregate: one server-side GROUP BY per type
    (engine.count_by), summed across types by key. Raises FieldNotSupported if
    `group_ref` isn't a bare source column on some type (caller falls back)."""
    counts: dict[Any, int] = {}
    for type_name in types:
        rows = engine.count_by(type_name, group_ref, filters=pushdown, limit=_MAX_GROUPS + 1)
        for key, n in rows:
            if key is None:
                continue
            counts[key] = counts.get(key, 0) + n
            if len(counts) > _MAX_GROUPS:
                raise SelectionError(
                    f"group_by {group_by!r} produced more than {_MAX_GROUPS} groups — too "
                    f"high-cardinality for a context-lookup aggregation; narrow the selection "
                    f"or group by a lower-cardinality field"
                )
    groups = [EntityGroup(key=k, count=c, value=None) for k, c in counts.items()]
    groups.sort(key=lambda g: _sort_key(g.count, descending=True))
    return groups


def aggregate_entities(
    engine: HenosisEngine,
    expression: str,
    group_by: str,
    *,
    types: list[str] | None = None,
    metric: str | None = None,
    aggregate: str = "count",
    limit: int = DEFAULT_LIMIT,
) -> list[EntityGroup]:
    """Group the entities matching `expression` by the scalar `group_by` CEL
    expression and return one `EntityGroup` per distinct key, ranked by the
    aggregate descending. `aggregate="count"` (default) counts members; the
    other aggregates (sum/avg/min/max) apply to the `metric` CEL expression
    (required for those) evaluated per entity. Bounded: at most `_MAX_GROUPS`
    distinct keys, else SelectionError — see the module ruling above."""
    expression = normalise_expression(engine, expression) or expression
    group_by = normalise_expression(engine, group_by) or group_by
    metric = normalise_expression(engine, metric)
    if aggregate != "count" and metric is None:
        raise SelectionError(f"aggregate={aggregate!r} needs a `metric` expression to aggregate")
    if aggregate != "count" and aggregate not in _AGGREGATES:
        raise SelectionError(
            f"unknown aggregate {aggregate!r} — valid: count, {', '.join(_AGGREGATES)}"
        )
    try:
        program = cel.compile(expression)
        key_program = cel.compile(group_by)
        metric_program = cel.compile(metric) if metric is not None else None
    except Exception as ex:  # noqa: BLE001 — CEL lib parse-error type
        raise SelectionError(f"invalid aggregate expression: {ex}") from ex

    if types is None:
        inferred = sorted(set(_TYPE_LITERAL_RE.findall(expression)))
        types = inferred or [t.name for t in engine.list_types() if not t.abstract]

    pushdown = _extract_pushdown_filters(expression)

    group_ref = _simple_field_ref(group_by)
    if (
        aggregate == "count"
        and metric is None
        and group_ref is not None
        and _fully_pushable(expression)
    ):
        try:
            return _aggregate_counted_in_source(engine, types, pushdown, group_ref, group_by)
        except FieldNotSupported:
            pass

    functions, prefetch = _build_functions(engine)
    props = _latest_props(expression, group_by, metric)
    rels = _related_names(expression, group_by, metric)
    derived_props = _derived_props(expression, group_by, metric)
    windows = _window_refs(expression, group_by, metric)
    fields = _scan_fields(expression, group_by, metric)
    _check_geo_refs(engine, expression, group_by, metric)
    counts: dict[Any, int] = {}
    metrics: dict[Any, list[float]] = {}
    first_error: tuple[str, str] | None = None
    for type_name in types:
        try:
            items = engine.list_entities(
                type_name, filters=pushdown, fields=fields, limit=limit
            ).items
        except HenosisError:
            continue
        if props or rels or derived_props or windows:
            prefetch(items, props, rels, derived_props, windows)
        for entity in items:
            ctx = Context(variables={"entity": _activation(entity)}, functions=functions)
            try:
                if not bool(program.execute(ctx)):
                    continue
                key = key_program.execute(ctx)
            except Exception as ex:  # noqa: BLE001 — missing key / no-data excludes the entity
                if first_error is None:
                    first_error = (entity.id, str(ex))
                continue
            if key is None:
                continue
            # A relationship key (related(...)) is a list: count the entity once per target.
            keys = list(dict.fromkeys(key)) if isinstance(key, list) else [key]
            val = None
            if metric_program is not None:
                try:
                    val = metric_program.execute(ctx)
                except Exception:  # noqa: BLE001 — a no-data metric just doesn't contribute
                    val = None
            for k in keys:
                counts[k] = counts.get(k, 0) + 1
                if len(counts) > _MAX_GROUPS:
                    raise SelectionError(
                        f"group_by {group_by!r} produced more than {_MAX_GROUPS} groups — too "
                        f"high-cardinality for a context-lookup aggregation; narrow the "
                        f"selection or group by a lower-cardinality field"
                    )
                if val is not None:
                    metrics.setdefault(k, []).append(float(val))

    if not counts and first_error is not None:
        eid, msg = first_error
        raise SelectionError(
            f"aggregate expression failed to evaluate (e.g. {eid!r}): {msg} — a predicate on a "
            f"maybe-missing field needs a guard: has(entity.state.x) or has_obs(entity, 'x')"
        )

    groups: list[EntityGroup] = []
    for key, count in counts.items():
        value: float | None = None
        if aggregate != "count":
            xs = metrics.get(key, [])
            value = _AGGREGATES[aggregate](xs) if xs else None
        groups.append(EntityGroup(key=key, count=count, value=value))
    groups.sort(
        key=lambda g: _sort_key(g.value if aggregate != "count" else g.count, descending=True)
    )
    return groups


def _evaluate_projection(proj_programs: dict[str, Any], ctx: Context) -> dict[str, Any]:
    """Compute each projected column for one matched entity. A column that
    errors (e.g. a no-data observation) is `None` rather than dropping the whole
    entity — it already passed the filter."""
    computed: dict[str, Any] = {}
    for name, prog in proj_programs.items():
        try:
            computed[name] = prog.execute(ctx)
        except Exception:  # noqa: BLE001 — CEL raises on missing key / no-data
            computed[name] = None
    return computed


def _resolve_order_value(
    order_program: Any,
    order_is_key: bool,
    order_by: str | None,
    computed: dict[str, Any] | None,
    ctx: Context,
) -> Any:
    if order_by is None:
        return _UNRANKED
    if order_is_key:
        return (computed or {}).get(order_by, _UNRANKED)
    try:
        return order_program.execute(ctx)
    except Exception:  # noqa: BLE001 — unrankable entity sorts last
        return _UNRANKED
