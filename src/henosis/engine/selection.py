"""CEL-based entity selection.

Evaluates a Common Expression Language string against the ontology to select a
*subset* of entities — the same contract the Canvas filter panel builds visually
and an MCP agent emits as a string.

Two-phase:
  1. Narrow which EntityTypes to scan (from `entity.type == '...'` literals, or
     a caller-supplied `types`, or all non-abstract types), and lift top-level
     string equality / IN predicates to source-side `list_entities` filters so
     the source does the filtering (scales to any volume — no scan cap).
  2. Evaluate the full expression per candidate over that already-narrowed set —
     attribute checks plus the domain functions has_obs/latest/avg/related — up
     to a generous `limit` (the per-entity fallback bound; no hard error).

CEL's `&&` short-circuits, so a cheap attribute clause placed before an
observation clause gates the expensive per-entity observation call for free.

All CEL-library interaction is isolated here so the implementation
(`common-expression-language`, a Rust-backed CEL) can be swapped without
touching the engine.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

import cel
from cel import Context

from henosis.engine.types import (
    Entity,
    EntityFilters,
    EntityGroup,
    FieldNotSupported,
    HenosisError,
    SelectionError,
)

if TYPE_CHECKING:
    from henosis.engine.engine import HenosisEngine

# Optimization hints only — never affect correctness (the full CEL eval still
# decides membership). Pull `entity.type == 'X'` literals out to narrow which
# types we scan, and top-level string equality / IN predicates out to
# source-side EntityFilters so the query pushes down to SQL instead of scanning
# every row.
_TYPE_LITERAL_RE = re.compile(r"entity\.type\s*==\s*['\"]([A-Za-z][A-Za-z0-9]*)['\"]")
_STR_EQ_RE = re.compile(r"entity\.(identity|state)\.([a-z_][a-z0-9_]*)\s*==\s*'([^']*)'")
_STR_IN_RE = re.compile(r"entity\.(identity|state)\.([a-z_][a-z0-9_]*)\s+in\s+\[([^\]]*)\]")
_NEGATION_RE = re.compile(r"!(?!=)")  # a `!` that isn't part of `!=` → negation
# A `order_by`/`group_by` that is a plain field reference (bare `account_balance`
# or `entity.identity.account_balance`) — no function call, so it may be a bare
# source column the engine can ORDER BY / GROUP BY server-side. Anything with a
# `(` (derived/related/latest) is a per-entity CEL expression and stays in Python.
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

# Max entities fetched+evaluated per type. Attribute predicates push down to
# SQL (below), so this only bounds the *per-entity* fallback (observation /
# related predicates).
DEFAULT_LIMIT = 10000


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


def _build_functions(engine: HenosisEngine) -> dict[str, Any]:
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
    yet collapse the whole candidate set into ONE fetch — a bulk batch-prefetch
    (a historian multi-tag fetch for tag-bound obs props, a grouped query for
    table/path-bound ones) remains a follow-up."""
    _NO_DATA = object()  # cached "known-missing" marker — never re-queried
    _latest_cache: dict[tuple[str, str], Any] = {}
    _points_cache: dict[tuple[str, str, str], list[float]] = {}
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

    def has_obs(entity: dict[str, Any], prop: str) -> bool:
        return _latest_obs(entity["id"], prop) is not _NO_DATA

    def latest(entity: dict[str, Any], prop: str) -> float:
        obs = _latest_obs(entity["id"], prop)
        if obs is _NO_DATA:
            # Guarded by has_obs in the injected form, so unreachable there. An
            # unguarded latest on missing data re-raises the engine's structured
            # error.
            return float(engine.get_latest_observation(entity["id"], prop).value)
        return float(obs.value)

    def _windowed(agg: str) -> Any:
        def fn(entity: dict[str, Any], prop: str, window: str) -> float:
            key = (entity["id"], prop, window)
            values = _points_cache.get(key)
            if values is None:
                to = datetime.now(UTC)
                frm = to - _window_to_timedelta(window)
                points = engine.get_observations(entity["id"], prop, frm, to).points
                values = [
                    float(p.value) for p in points if isinstance(p.value, (int, float, bool))
                ]
                _points_cache[key] = values
            if not values:
                return 0.0  # guarded by has_obs; never the deciding value
            return {
                "avg": sum(values) / len(values),
                "min": min(values),
                "max": max(values),
                "sum": sum(values),
                "count": float(len(values)),
            }[agg]

        return fn

    def search(entity: dict[str, Any], text: str) -> bool:
        needle = text.lower()
        return any(
            isinstance(v, str) and needle in v.lower()
            for v in entity.get("identity", {}).values()
        )

    def related(
        entity: dict[str, Any], relationship: str, direction: str = "outbound"
    ) -> list[str]:
        # Neighbour ids across one relationship. Outbound (default) follows the
        # relationship this entity declares — e.g. `'operator:santos' in
        # related(entity, 'operator')` selects entities operated by Santos.
        # `related(entity, rel, 'inbound')` follows edges pointing *at* this
        # entity — e.g. `size(related(entity, 'targets', 'inbound'))` counts the
        # interventions that target this well, which an outbound projection
        # cannot reach. Inbound is graph-backed ("as of last sync"); outbound is
        # live. No data / unbound relationship → empty list; the per-entity cap
        # keeps it bounded.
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

    def derived(entity: dict[str, Any], prop: str) -> Any:
        # Value of a state property computed per entity via the engine — the way
        # to rank/project a derived_from metric (e.g. constraint_ratio) that
        # list_entities does not populate, so
        # order_by="derived(entity,'constraint_ratio')" works in one call.
        # Bounded by the per-entity cap like latest/related; no data → null.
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
    }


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
    return {
        "type": e.type,
        "id": e.id,
        "identity": {k: _cel_value(v) for k, v in e.identity.items()},
        "state": {k: _cel_value(v) for k, v in e.state.items()},
        "spatial": e.spatial or {},
    }


# Sorts to the very end regardless of direction — used for entities whose
# `order_by` value is missing/None or errored, so they never displace ranked ones.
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
    # Non-numeric (string) sort keys always sort ascending; `descending` applies
    # to numeric ranking only.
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
            # The selection fully pushed, so every fetched row matches; re-checking
            # the predicate is a cheap correctness backstop (never fetches more).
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

    Ranking needs the *whole* matched set before it can pick the top ones, so
    with `order_by` the per-entity scan runs to `DEFAULT_LIMIT` (the generous
    bound) and `limit` truncates only the final ranked output. Without ordering,
    `limit` bounds the scan directly (early return), as before.

    `types` narrows which EntityTypes are scanned (the frontend derives it from
    the query builder; agents may omit it). When omitted, candidate types are
    inferred from `entity.type == '...'` literals, else every non-abstract type.
    """
    try:
        program = cel.compile(expression)
    except Exception as ex:  # noqa: BLE001 — the CEL lib raises its own parse-error type
        raise SelectionError(f"invalid selection expression: {ex}") from ex

    proj_programs, order_program, order_is_key = _compile_projection(project, order_by)

    if types is None:
        inferred = sorted(set(_TYPE_LITERAL_RE.findall(expression)))
        types = inferred or [t.name for t in engine.list_types() if not t.abstract]

    # Ordering evaluates every candidate before ranking, so the scan runs to the
    # full bound and `limit` only trims the sorted output.
    ranking = order_by is not None
    scan_limit = DEFAULT_LIMIT if ranking else limit

    pushdown = _extract_pushdown_filters(expression)
    functions = _build_functions(engine)

    # Fast path: rank in the source. When order_by is a bare source column and the
    # whole selection pushes to filters, each type returns its own top-`limit` rows
    # already ordered (list_entities pushes ORDER BY <col> LIMIT). A projected
    # order_by or a non-pushable predicate takes the scan-and-rank path below; a
    # per-type expr-column order falls back there via FieldNotSupported.
    order_ref = _simple_field_ref(order_by) if order_by is not None else None
    if (
        order_ref is not None
        and (project is None or order_by not in project)
        and _fully_pushable(expression)
    ):
        try:
            return _select_ranked_in_source(
                engine, program, types, limit, proj_programs, functions, pushdown,
                order_ref, descending,
            )
        except FieldNotSupported:
            pass  # order field isn't a bare source column on some type — scan+rank

    results: list[tuple[Any, Entity]] = []
    first_error: tuple[str, str] | None = None
    for type_name in types:
        try:
            items = engine.list_entities(type_name, filters=pushdown, limit=scan_limit).items
        except HenosisError:
            continue  # schema-only, unfetchable, or type lacks a pushed-down field
        for entity in items:
            ctx = Context(variables={"entity": _activation(entity)}, functions=functions)
            try:
                matched = bool(program.execute(ctx))
            except Exception as ex:  # noqa: BLE001 — CEL raises on a missing key / no-data
                # An entity that can't satisfy the predicate (a type lacking the
                # referenced attribute, or an observation with no data) is simply
                # excluded — graceful for a cross-type filter. A genuine mistake
                # (bad function/typo) errors on *every* entity and surfaces below.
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
            f"selection expression failed to evaluate (e.g. {eid!r}): {msg} — a predicate on a "
            f"maybe-missing field needs a guard: has(entity.state.x) or has_obs(entity, 'x')"
        )

    if ranking:
        results.sort(key=lambda pair: _sort_key(pair[0], descending))
        results = results[:limit]
    return [e for _, e in results]


# Bounded group-by aggregation over the already-scoped set: one key, one
# aggregate per group ("wells per status", "avg gas_rate per field"). Reuses
# select's own scan/match, offers only the fixed aggregate set below (no arbitrary
# SQL, no joins, no HAVING), and caps the group count — a high-cardinality
# group_by errors rather than degrading into a full table scan.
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

    # Fast path: count in the source. A count roll-up grouped by a bare source
    # column, over a fully-pushable selection, runs as one server-side GROUP BY per
    # type (engine.count_by). Metric aggregates (sum/avg/…) and expr-column groups
    # take the per-entity path below.
    group_ref = _simple_field_ref(group_by)
    if aggregate == "count" and metric is None and group_ref is not None and _fully_pushable(
        expression
    ):
        try:
            return _aggregate_counted_in_source(engine, types, pushdown, group_ref, group_by)
        except FieldNotSupported:
            pass  # group field isn't a bare source column on some type — per-entity tally

    functions = _build_functions(engine)
    counts: dict[Any, int] = {}
    metrics: dict[Any, list[float]] = {}
    first_error: tuple[str, str] | None = None
    for type_name in types:
        try:
            items = engine.list_entities(type_name, filters=pushdown, limit=limit).items
        except HenosisError:
            continue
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
            counts[key] = counts.get(key, 0) + 1
            if len(counts) > _MAX_GROUPS:
                raise SelectionError(
                    f"group_by {group_by!r} produced more than {_MAX_GROUPS} groups — too "
                    f"high-cardinality for a context-lookup aggregation; narrow the selection "
                    f"or group by a lower-cardinality field"
                )
            if metric_program is not None:
                try:
                    val = metric_program.execute(ctx)
                except Exception:  # noqa: BLE001 — a no-data metric just doesn't contribute
                    val = None
                if val is not None:
                    metrics.setdefault(key, []).append(float(val))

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
    # Rank by the aggregate (count, or the applied metric) descending, so the top
    # group leads — unranked (no-metric) groups sort last.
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
