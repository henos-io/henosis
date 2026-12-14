"""Generates the SQL for get_entity/list_entities/count_entities/
get_relationships against a resolved PrimaryBinding. No method here calls
`.execute()` — engine.py is the one place that does, so it's also the one
place that wraps duckdb.Error into ConnectorError.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any

import duckdb

from henosis.connectors.attach_base import ScanPushdown, sql_literal
from henosis.connectors.duckdb_ext import AttachedConnection
from henosis.engine.types import (
    EntityFilters,
    EntityNotFound,
    FieldNotFound,
    FieldNotSupported,
    TemporalError,
    options_hint,
)
from henosis.ontology import store
from henosis.ontology.store import PrimaryBinding

_RANGE_OPS = {"gte": ">=", "lte": "<=", "gt": ">", "lt": "<"}

_DURATION_RE = re.compile(r"^(\d+)([smhdw])$")
_DURATION_INTERVAL_UNIT = {"s": "SECOND", "m": "MINUTE", "h": "HOUR", "d": "DAY", "w": "WEEK"}
_DURATION_TIMEDELTA_UNIT = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days", "w": "weeks"}
_GRAIN_INTERVAL_UNIT = {"daily": "DAY", "monthly": "MONTH", "yearly": "YEAR"}
_OBS_AGG_SQL = {"mean": "avg", "min": "min", "max": "max", "sum": "sum"}


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def column_sql(mapping_value: Any) -> str:
    """`mapping_value` is a compiled column_mapping entry: either a bare
    column name (str) or `{"expr": "<sql>"}` (from an ExprColumn)."""
    if isinstance(mapping_value, str):
        return _quote_ident(mapping_value)
    return f"({mapping_value['expr']})"


def strip_id_prefix(binding: PrimaryBinding, entity_id: str) -> str:
    if not entity_id.startswith(binding.id_prefix):
        raise EntityNotFound(
            f"{entity_id!r} does not match {binding.entity_type_name!r}'s "
            f"id_prefix {binding.id_prefix!r}"
        )
    return entity_id[len(binding.id_prefix) :]


def _is_declared_but_unsupported(
    con: duckdb.DuckDBPyConnection, entity_type_name: str, path: str
) -> bool:
    """True if `path` names a real, declared field/relationship/observation/
    document on this EntityType that there's no mechanism to resolve here
    (derived state, relationships, observations, documents, or a
    section-override binding). False means the path doesn't exist at all
    (FieldNotFound territory)."""
    section, _, name = path.partition(".")
    if section == "relationships":
        return any(r.name == name for r in store.list_relationship_types(con, entity_type_name))
    if section in ("observations", "identity", "state"):
        return any(
            p.section == section and p.name == name
            for p in store.list_properties(con, entity_type_name)
        )
    if section == "documents":
        return any(d.name == name for d in store.list_entity_documents(con, entity_type_name))
    if section == "spatial":
        return name == "geometry" and store.get_entity_spatial(con, entity_type_name) is not None
    return False


def _is_derived_state_property(
    con: duckdb.DuckDBPyConnection, entity_type_name: str, name: str
) -> bool:
    prop = store.get_property(con, entity_type_name, "state", name)
    return prop is not None and prop.derived_from is not None


def resolve_projection(
    con: duckdb.DuckDBPyConnection,
    binding: PrimaryBinding,
    fields: list[str] | None,
    *,
    include_derived_state: bool = False,
) -> list[str]:
    """None -> default projection (identity + state, sourced fields only —
    derived state is never included by default because it requires
    additional queries, so it must be requested explicitly). ["*"] -> every
    sourced field across identity/state/spatial (relationships/observations/
    documents are excluded even under a wildcard — there's no mechanism to
    resolve them here; derived state is likewise excluded from wildcard).
    Explicit paths may mix bare paths with "<section>.*" wildcards.

    `include_derived_state=True` (get_entity only) allows an *explicitly*
    named "state.<derived property>" token through instead of raising
    FieldNotSupported; the caller then evaluates it separately (it's never
    in binding.column_mapping, so the returned list may mix sourced and
    derived paths — callers partition on membership in column_mapping).
    """
    available = sorted(binding.column_mapping.keys())

    if fields is None:
        return [p for p in available if p.split(".", 1)[0] in ("identity", "state")]

    resolved: list[str] = []
    seen: set[str] = set()

    def _add(path: str) -> None:
        if path not in seen:
            seen.add(path)
            resolved.append(path)

    for token in fields:
        if token == "*":
            for p in available:
                _add(p)
            continue
        if token.endswith(".*"):
            section = token[: -len(".*")]
            for p in available:
                if p.split(".", 1)[0] == section:
                    _add(p)
            continue
        if token in available:
            _add(token)
            continue
        if (
            include_derived_state
            and token.startswith("state.")
            and _is_derived_state_property(con, binding.entity_type_name, token.split(".", 1)[1])
        ):
            _add(token)
            continue
        if _is_declared_but_unsupported(con, binding.entity_type_name, token):
            raise FieldNotSupported(
                f"{token!r} is declared on {binding.entity_type_name!r} but cannot be resolved "
                f"by this phase (relationships/observations/documents, derived state, and "
                f"section-override bindings aren't fetchable yet — see ENGINE_INTERFACE.md)"
            )
        raise FieldNotFound(
            f"{token!r} is not a declared field on {binding.entity_type_name!r}"
            + options_hint(token, available, label="fields")
        )

    return resolved


def build_select_list(binding: PrimaryBinding, projection: list[str]) -> str:
    cols = [f'{_quote_ident(binding.id_column)} AS {_quote_ident("__id__")}']
    for path in projection:
        cols.append(f"{column_sql(binding.column_mapping[path])} AS {_quote_ident(path)}")
    return ", ".join(cols)


def build_where_clause(
    binding: PrimaryBinding, filters: EntityFilters | None
) -> tuple[str, list[Any]]:
    if filters is None or not filters.properties:
        return "", []

    clauses: list[str] = []
    params: list[Any] = []
    for path, value in filters.properties.items():
        mapping_value = binding.column_mapping.get(path)
        if mapping_value is None:
            raise FieldNotFound(
                f"filter field {path!r} is not a declared, sourced field on "
                f"{binding.entity_type_name!r}"
                + options_hint(path, binding.column_mapping.keys(), label="sourced fields")
            )
        sql_col = column_sql(mapping_value)
        if isinstance(value, list):
            clauses.append(_in_clause(sql_col, value, params))
        elif isinstance(value, dict):
            for op_key, op_value in value.items():
                if op_key == "in":
                    if not isinstance(op_value, list):
                        raise ValueError(f"'in' operator for filter {path!r} expects a list")
                    clauses.append(_in_clause(sql_col, op_value, params))
                elif op_key in _RANGE_OPS:
                    clauses.append(f"{sql_col} {_RANGE_OPS[op_key]} ?")
                    params.append(op_value)
                else:
                    raise ValueError(
                        f"unknown filter operator {op_key!r} for filter {path!r} "
                        f"(expected one of {sorted(_RANGE_OPS)} or 'in')"
                    )
        else:
            clauses.append(f"{sql_col} = ?")
            params.append(value)
    return " AND ".join(clauses), params


def _in_clause(sql_col: str, values: list[Any], params: list[Any]) -> str:
    """`col IN (?, ?, …)` — an empty list matches nothing (FALSE), so a
    facet with every value unchecked returns no rows rather than everything."""
    if not values:
        return "FALSE"
    placeholders = ", ".join(["?"] * len(values))
    params.extend(values)
    return f"{sql_col} IN ({placeholders})"


def build_temporal_clause(
    binding: PrimaryBinding, at: datetime | None
) -> tuple[str, list[Any]]:
    has_temporal = binding.valid_from_column is not None and binding.valid_to_column is not None

    if at is None:
        if binding.valid_to_column is not None:
            return f"{_quote_ident(binding.valid_to_column)} IS NULL", []
        return "", []

    if not has_temporal:
        raise TemporalError(
            f"{binding.entity_type_name!r}'s primary binding declares no "
            f"valid_from_column/valid_to_column — a point-in-time (at=...) query isn't "
            f"resolvable against an unversioned source"
        )
    assert binding.valid_from_column is not None
    assert binding.valid_to_column is not None
    from_col = _quote_ident(binding.valid_from_column)
    to_col = _quote_ident(binding.valid_to_column)
    return f"{from_col} <= ? AND ({to_col} IS NULL OR {to_col} > ?)", [at, at]


def _combine_where(
    where_sql: str, temporal_sql: str, where_params: list[Any], temporal_params: list[Any]
) -> tuple[str, list[Any]]:
    parts = [c for c in (where_sql, temporal_sql) if c]
    clause = f" WHERE {' AND '.join(parts)}" if parts else ""
    return clause, [*where_params, *temporal_params]


def _native_literal(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, datetime):
        return f"CAST({sql_literal(value.strftime('%Y-%m-%d %H:%M:%S'))} AS TIMESTAMP)"
    if isinstance(value, date):
        return f"CAST({sql_literal(value.isoformat())} AS DATE)"
    return sql_literal(str(value))


def _native_in(col: str, values: list[Any]) -> str:
    if not values:
        return "FALSE"
    return f"{col} IN ({', '.join(_native_literal(v) for v in values)})"


def _native_predicate(col: str, value: Any) -> str | None:
    """One filter predicate as native SQL, or None when its operator set isn't
    pushable — the DuckDB builder stays the single validator, so an unknown
    operator errors there, not here."""
    if isinstance(value, list):
        return _native_in(col, value)
    if isinstance(value, dict):
        parts: list[str] = []
        for op_key, op_value in value.items():
            if op_key == "in" and isinstance(op_value, list):
                parts.append(_native_in(col, op_value))
            elif op_key in _RANGE_OPS:
                parts.append(f"{col} {_RANGE_OPS[op_key]} {_native_literal(op_value)}")
            else:
                return None
        return " AND ".join(parts) if parts else None
    return f"{col} = {_native_literal(value)}"


def _native_filters(binding: PrimaryBinding, filters: EntityFilters | None) -> tuple[str, bool]:
    """(native predicate, fully_pushable) for `filters`. Only bare-column
    predicates push; when any is left behind `fully_pushable` is False and the
    caller must NOT also push a LIMIT/ORDER — rows the source didn't filter
    would be cut before the DuckDB-side WHERE runs."""
    if filters is None or not filters.properties:
        return "", True
    clauses: list[str] = []
    fully = True
    for path, value in filters.properties.items():
        mapping_value = binding.column_mapping.get(path)
        if not isinstance(mapping_value, str):
            fully = False
            continue
        native = _native_predicate(_quote_ident(mapping_value), value)
        if native is None:
            fully = False
            continue
        clauses.append(native)
    return " AND ".join(clauses), fully


def _native_temporal(binding: PrimaryBinding, at: datetime | None) -> str:
    """Temporal predicate as native SQL — always on bare valid_from/valid_to
    columns, hence always pushable. Empty for an unversioned binding at=None;
    the at-against-unversioned case is rejected up front in build_temporal_clause."""
    if at is None:
        if binding.valid_to_column is not None:
            return f"{_quote_ident(binding.valid_to_column)} IS NULL"
        return ""
    assert binding.valid_from_column is not None and binding.valid_to_column is not None
    from_col = _quote_ident(binding.valid_from_column)
    to_col = _quote_ident(binding.valid_to_column)
    lit = _native_literal(at)
    return f"{from_col} <= {lit} AND ({to_col} IS NULL OR {to_col} > {lit})"


def _and_native(parts: list[str]) -> str:
    return " AND ".join(p for p in parts if p)


def build_get_entity_query(
    binding: PrimaryBinding,
    attached: AttachedConnection,
    projection: list[str],
    entity_id: str,
    at: datetime | None,
) -> tuple[str, list[Any]]:
    raw_id = strip_id_prefix(binding, entity_id)
    select_list = build_select_list(binding, projection)
    id_native = f"{_quote_ident(binding.id_column)} = {_native_literal(raw_id)}"
    pushdown = ScanPushdown(
        where=_and_native([id_native, _native_temporal(binding, at)]), limit=1
    )
    from_clause = attached.scan(binding.source_table, pushdown)
    temporal_sql, temporal_params = build_temporal_clause(binding, at)
    where_clause, params = _combine_where(
        f"{_quote_ident(binding.id_column)} = ?", temporal_sql, [raw_id], temporal_params
    )
    sql = f"SELECT {select_list} FROM {from_clause}{where_clause} LIMIT 1"
    return sql, params


def build_get_entities_query(
    binding: PrimaryBinding,
    attached: AttachedConnection,
    projection: list[str],
    entity_ids: list[str],
) -> tuple[str, list[Any]]:
    """Current rows of many entities of one type by id, in one read."""
    raw_ids = [strip_id_prefix(binding, eid) for eid in entity_ids]
    select_list = build_select_list(binding, projection)
    id_col = _quote_ident(binding.id_column)
    native = f"{id_col} IN ({', '.join(_native_literal(r) for r in raw_ids)})"
    pushdown = ScanPushdown(where=_and_native([native, _native_temporal(binding, None)]))
    from_clause = attached.scan(binding.source_table, pushdown)
    temporal_sql, temporal_params = build_temporal_clause(binding, None)
    where_clause, params = _combine_where(native, temporal_sql, [], temporal_params)
    return f"SELECT {select_list} FROM {from_clause}{where_clause}", params


def build_list_entities_query(
    binding: PrimaryBinding,
    attached: AttachedConnection,
    projection: list[str],
    filters: EntityFilters | None,
    at: datetime | None,
    limit: int,
    offset: int,
    order_path: str | None = None,
    descending: bool = False,
) -> tuple[str, list[Any]]:
    select_list = build_select_list(binding, projection)
    filt_native, fully = _native_filters(binding, filters)
    id_col = _quote_ident(binding.id_column)
    if order_path is not None:
        order_col = _quote_ident(binding.column_mapping[order_path])
        dir_sql = " DESC" if descending else ""
        order_sql = f"{order_col}{dir_sql}, {id_col}"
    else:
        order_sql = id_col
    pushdown = ScanPushdown(
        where=_and_native([filt_native, _native_temporal(binding, at)]),
        order_by=order_sql if fully else "",
        limit=limit + offset if fully else None,
    )
    from_clause = attached.scan(binding.source_table, pushdown)
    where_sql, where_params = build_where_clause(binding, filters)
    temporal_sql, temporal_params = build_temporal_clause(binding, at)
    where_clause, params = _combine_where(where_sql, temporal_sql, where_params, temporal_params)
    sql = (
        f"SELECT {select_list} FROM {from_clause}{where_clause} ORDER BY {order_sql} "
        f"LIMIT ? OFFSET ?"
    )
    return sql, [*params, limit, offset]


def build_search_query(
    binding: PrimaryBinding,
    attached: AttachedConnection,
    projection: list[str],
    search_paths: list[str],
    query: str,
    at: datetime | None,
    limit: int,
) -> tuple[str, list[Any]]:
    """Case-insensitive substring match (ILIKE `%query%`) over the given
    sourced string identity columns, OR-combined — a name/label finder over
    identity columns, not a ranked search engine."""
    select_list = build_select_list(binding, projection)
    like_sql = " OR ".join(
        f"{column_sql(binding.column_mapping[p])} ILIKE ?" for p in search_paths
    )
    search_params: list[Any] = [f"%{query}%"] * len(search_paths)
    if all(isinstance(binding.column_mapping[p], str) for p in search_paths):
        like_native = " OR ".join(
            f"{_quote_ident(binding.column_mapping[p])} ILIKE {_native_literal(f'%{query}%')}"
            for p in search_paths
        )
        pushdown = ScanPushdown(
            where=_and_native([f"({like_native})", _native_temporal(binding, at)]),
            order_by=_quote_ident(binding.id_column),
            limit=limit,
        )
    else:
        pushdown = ScanPushdown()
    from_clause = attached.scan(binding.source_table, pushdown)
    temporal_sql, temporal_params = build_temporal_clause(binding, at)
    where_clause, params = _combine_where(
        f"({like_sql})", temporal_sql, search_params, temporal_params
    )
    sql = f'SELECT {select_list} FROM {from_clause}{where_clause} ORDER BY "__id__" LIMIT ?'
    return sql, [*params, limit]


def build_facet_values_query(
    binding: PrimaryBinding,
    attached: AttachedConnection,
    field: str,
    limit: int,
) -> tuple[str, list[Any]]:
    """Distinct values of one sourced field with occurrence counts, most
    common first — to populate a filter facet's value picker. Current rows
    only (SCD2 `valid_to IS NULL`)."""
    mapping_value = binding.column_mapping[field]
    if attached.pushes_down and isinstance(mapping_value, str):
        col = _quote_ident(mapping_value)
        pushdown = ScanPushdown(
            select=f"{col} AS v, count(*) AS n",
            where=_native_temporal(binding, None),
            group_by="1",
            order_by="n DESC, 1",
            limit=limit,
        )
        return f"SELECT * FROM {attached.scan(binding.source_table, pushdown)}", []
    col_sql = column_sql(mapping_value)
    from_clause = attached.from_clause(binding.source_table)
    temporal_sql, temporal_params = build_temporal_clause(binding, None)
    where = f" WHERE {temporal_sql}" if temporal_sql else ""
    sql = (
        f"SELECT {col_sql} AS v, count(*) AS n FROM {from_clause}{where} "
        f"GROUP BY 1 ORDER BY n DESC, 1 LIMIT ?"
    )
    return sql, [*temporal_params, limit]


def build_group_count_query(
    binding: PrimaryBinding,
    attached: AttachedConnection,
    field: str,
    filters: EntityFilters | None,
    at: datetime | None,
    limit: int,
) -> tuple[str, list[Any]]:
    """`(group value, count)` rows for a sourced field, filtered — the pushed
    counterpart of selection.aggregate_entities' count roll-up, so a "N per
    <field>" answer runs as one server-side GROUP BY instead of streaming
    `limit` rows to tally in Python. `field` is caller-validated as a bare sourced
    column. Pushes the whole roll-up (predicate + GROUP BY + count) when every
    filter pushes on a pushdown connection; else DuckDB groups locally."""
    col = _quote_ident(binding.column_mapping[field])
    filt_native, fully = _native_filters(binding, filters)
    if attached.pushes_down and fully:
        where = _and_native([filt_native, _native_temporal(binding, at)])
        pushdown = ScanPushdown(
            select=f"{col} AS v, count(*) AS n",
            where=where,
            group_by="1",
            order_by="n DESC, 1",
            limit=limit,
        )
        return f"SELECT * FROM {attached.scan(binding.source_table, pushdown)}", []
    from_clause = attached.from_clause(binding.source_table)
    where_sql, where_params = build_where_clause(binding, filters)
    temporal_sql, temporal_params = build_temporal_clause(binding, at)
    where_clause, params = _combine_where(where_sql, temporal_sql, where_params, temporal_params)
    sql = (
        f"SELECT {col} AS v, count(*) AS n FROM {from_clause}{where_clause} "
        f"GROUP BY 1 ORDER BY n DESC, 1 LIMIT ?"
    )
    return sql, [*params, limit]


def build_table_count_query(attached: AttachedConnection, table: str) -> str:
    """`count(*)` of a raw source table (no binding) — `henosis sync`'s pre-flight
    size check. Pushed server-side on a pushdown connection, so counting a
    billion-row fact table is a pruned/metadata scan in the warehouse, not a
    transfer; a non-pushdown source counts its (local) table directly."""
    if attached.pushes_down:
        return f"SELECT * FROM {attached.scan(table, ScanPushdown(select='count(*)'))}"
    return f"SELECT count(*) FROM {attached.from_clause(table)}"


def build_count_query(
    binding: PrimaryBinding,
    attached: AttachedConnection,
    filters: EntityFilters | None,
    at: datetime | None,
) -> tuple[str, list[Any]]:
    if attached.pushes_down:
        filt_native, fully = _native_filters(binding, filters)
        if fully:
            native_where = _and_native([filt_native, _native_temporal(binding, at)])
            pushdown = ScanPushdown(select="count(*)", where=native_where)
            return f"SELECT * FROM {attached.scan(binding.source_table, pushdown)}", []
    from_clause = attached.from_clause(binding.source_table)
    where_sql, where_params = build_where_clause(binding, filters)
    temporal_sql, temporal_params = build_temporal_clause(binding, at)
    where_clause, params = _combine_where(where_sql, temporal_sql, where_params, temporal_params)
    return (
        f"SELECT count({_quote_ident(binding.id_column)}) FROM {from_clause}{where_clause}",
        params,
    )


def build_fk_lookup_query(
    binding: PrimaryBinding,
    attached: AttachedConnection,
    fk_column: str,
    raw_id: str,
    pose_column: str | None = None,
) -> tuple[str, list[Any]]:
    id_col = _quote_ident(binding.id_column)
    from_clause = attached.scan(
        binding.source_table, ScanPushdown(where=f"{id_col} = {_native_literal(raw_id)}")
    )
    select = _quote_ident(fk_column)
    if pose_column is not None:
        select += f", {_quote_ident(pose_column)}"
    return (f"SELECT {select} FROM {from_clause} WHERE {id_col} = ?", [raw_id])


def build_via_table_query(
    attached: AttachedConnection,
    via_table: str,
    via_from_column: str,
    via_to_column: str,
    raw_id: str,
    pose_column: str | None = None,
) -> tuple[str, list[Any]]:
    from_col = _quote_ident(via_from_column)
    from_clause = attached.scan(
        via_table, ScanPushdown(where=f"{from_col} = {_native_literal(raw_id)}")
    )
    select = _quote_ident(via_to_column)
    if pose_column is not None:
        select += f", {_quote_ident(pose_column)}"
    return (f"SELECT {select} FROM {from_clause} WHERE {from_col} = ?", [raw_id])


def build_link_batch_query(
    binding: PrimaryBinding,
    attached: AttachedConnection,
    rel_binding: dict[str, Any],
    raw_ids: list[str],
) -> tuple[str, list[Any]]:
    """(source raw id, target raw id) rows for many entities' outbound relationship: the
    batched build_fk_lookup_query / build_via_table_query."""
    pushed = ", ".join(_native_literal(r) for r in raw_ids)
    if "column" in rel_binding:
        key, target, table = binding.id_column, rel_binding["column"], binding.source_table
    else:
        key, target = rel_binding["via_from_column"], rel_binding["via_to_column"]
        table = rel_binding["via_table"]
    k, t = _quote_ident(key), _quote_ident(target)
    from_clause = attached.scan(table, ScanPushdown(where=f"{k} IN ({pushed})"))
    return f"SELECT {k}, {t} FROM {from_clause} WHERE {k} IN ({pushed})", []


def build_node_scan_query(binding: PrimaryBinding, attached: AttachedConnection) -> str:
    """Every entity id of this type, for the graph_nodes upsert."""
    id_col = _quote_ident(binding.id_column)
    from_clause = attached.scan(binding.source_table, ScanPushdown(select=id_col))
    return f"SELECT {id_col} FROM {from_clause}"


def build_fk_edge_scan_query(
    binding: PrimaryBinding, attached: AttachedConnection, fk_column: str
) -> str:
    """(from_raw, to_raw) for a simple-FK relationship — the FK lives on the
    entity's own row, so this scans the primary table."""
    id_col = _quote_ident(binding.id_column)
    fk = _quote_ident(fk_column)
    from_clause = attached.scan(
        binding.source_table, ScanPushdown(select=f"{id_col}, {fk}", where=f"{fk} IS NOT NULL")
    )
    return f"SELECT {id_col}, {fk} FROM {from_clause} WHERE {fk} IS NOT NULL"


def build_via_edge_scan_query(
    attached: AttachedConnection, via_table: str, via_from_column: str, via_to_column: str
) -> str:
    """(from_raw, to_raw) for a join-table (many-to-many) relationship."""
    from_col = _quote_ident(via_from_column)
    to_col = _quote_ident(via_to_column)
    from_clause = attached.scan(
        via_table,
        ScanPushdown(
            select=f"{from_col}, {to_col}",
            where=f"{from_col} IS NOT NULL AND {to_col} IS NOT NULL",
        ),
    )
    return (
        f"SELECT {from_col}, {to_col} FROM {from_clause} "
        f"WHERE {from_col} IS NOT NULL AND {to_col} IS NOT NULL"
    )


def _parse_duration(duration: str) -> tuple[int, str]:
    match = _DURATION_RE.fullmatch(duration)
    if match is None:
        raise ValueError(f"duration must match '<int>[smhdw]', e.g. '30d', got {duration!r}")
    n, unit = match.groups()
    return int(n), unit


def _duration_to_interval_sql(duration: str) -> str:
    n, unit = _parse_duration(duration)
    return f"INTERVAL {n} {_DURATION_INTERVAL_UNIT[unit]}"


def _duration_to_timedelta(duration: str) -> timedelta:
    n, unit = _parse_duration(duration)
    return timedelta(**{_DURATION_TIMEDELTA_UNIT[unit]: n})


def _escape_entity_id_for_path(entity_id: str) -> str:
    """A literal ':' is illegal in an NTFS path component, so it is
    substituted with '_'. Must match the write-side escaping that produced
    the observation files."""
    return entity_id.replace(":", "_")


def resolve_observation_path(path_template: str, entity_id: str, property: str) -> str:
    return path_template.format(entity_id=_escape_entity_id_for_path(entity_id), property=property)


def resolve_document_path(path_template: str, entity_id: str) -> str:
    """Document counterpart of resolve_observation_path — same entity-id
    escaping. A template with no `{entity_id}` placeholder is a constant
    path: every instance shares one document (e.g. one asset model for
    the whole type)."""
    return path_template.format(entity_id=_escape_entity_id_for_path(entity_id))


def resolve_observation_source(
    data_source: dict[str, Any],
    attached: AttachedConnection,
    entity_id: str,
    raw_id: str,
    property: str,
) -> tuple[str, str, list[Any]]:
    """Resolves either the file or table observation binding shape into a
    (from_clause, extra_where_sql, extra_where_params) triple every
    downstream query builder below composes uniformly. The file shape's
    templated path already scopes to one entity (extra_where_sql=""); the
    table shape needs an explicit WHERE on entity_id_column. Callers must
    have already confirmed the shape is one of these two (tag/AF/topic
    shapes raise NotImplementedError at the engine layer, before this is
    called).
    """
    if "path_template" in data_source:
        path = resolve_observation_path(data_source["path_template"], entity_id, property)
        return attached.from_clause(path), "", []
    col = _quote_ident(data_source["entity_id_column"])
    from_clause = attached.scan(
        data_source["table"], ScanPushdown(where=f"{col} = {_native_literal(raw_id)}")
    )
    return from_clause, f"{col} = ?", [raw_id]


def _observation_agg_sql(aggregation: str, value_sql: str, timestamp_sql: str) -> str:
    if aggregation == "last":
        return f"arg_max({value_sql}, {timestamp_sql})"
    if aggregation not in _OBS_AGG_SQL:
        raise ValueError(
            f"unknown aggregation {aggregation!r} (expected one of "
            f"{sorted([*_OBS_AGG_SQL, 'last'])})"
        )
    return f"{_OBS_AGG_SQL[aggregation]}({value_sql})"


def build_observations_query(
    from_clause: str,
    extra_where_sql: str,
    extra_where_params: list[Any],
    timestamp_col: str,
    value_col: str,
    from_: datetime,
    to: datetime,
    resolution: str | None,
    aggregation: str,
    value_type: str,
) -> tuple[str, list[Any]]:
    if value_type == "geometry" and aggregation != "last":
        raise ValueError(
            f"aggregation={aggregation!r} is not meaningful against a geometry-valued "
            f"observation (WKT text) — only 'last' is supported"
        )
    ts = f"CAST({_quote_ident(timestamp_col)} AS TIMESTAMP)"
    val = _quote_ident(value_col)
    where_parts = [p for p in (extra_where_sql, f"{ts} >= ? AND {ts} <= ?") if p]
    where_clause = f" WHERE {' AND '.join(where_parts)}"
    params: list[Any] = [*extra_where_params, from_, to]

    if resolution is None:
        sql = f"SELECT {ts} AS at, {val} AS value FROM {from_clause}{where_clause} ORDER BY {ts}"
        return sql, params

    bucket = f"time_bucket({_duration_to_interval_sql(resolution)}, {ts})"
    agg_expr = _observation_agg_sql(aggregation, val, ts)
    sql = (
        f"SELECT {bucket} AS at, {agg_expr} AS value FROM {from_clause}{where_clause} "
        f"GROUP BY 1 ORDER BY 1"
    )
    return sql, params


def build_latest_observation_query(
    from_clause: str,
    extra_where_sql: str,
    extra_where_params: list[Any],
    timestamp_col: str,
    value_col: str,
) -> tuple[str, list[Any]]:
    ts = f"CAST({_quote_ident(timestamp_col)} AS TIMESTAMP)"
    val = _quote_ident(value_col)
    where_clause = f" WHERE {extra_where_sql}" if extra_where_sql else ""
    sql = (
        f"SELECT {ts} AS at, {val} AS value FROM {from_clause}{where_clause} "
        f"ORDER BY {ts} DESC LIMIT 1"
    )
    return sql, list(extra_where_params)


def build_latest_per_file_query(timestamp_col: str, value_col: str) -> str:
    """Newest row of each Parquet file in the `?` list, keyed by filename (a batched
    build_latest_observation_query for file-per-entity bindings)."""
    ts = f"CAST({_quote_ident(timestamp_col)} AS TIMESTAMP)"
    val = _quote_ident(value_col)
    return (
        f"SELECT filename, max({ts}) AS at, arg_max({val}, {ts}) AS value "
        f"FROM read_parquet(?, filename = true, union_by_name = true) GROUP BY filename"
    )


def resolve_observation_table_batch(
    data_source: dict[str, Any], attached: AttachedConnection, raw_ids: list[str]
) -> tuple[str, str]:
    """(from_clause, sql) for the newest row per entity of a table-shaped observation binding,
    filtered to `raw_ids` in the source and again in DuckDB. Ids are inlined: a bound
    parameter per id is slow in DuckDB's Python API."""
    col = _quote_ident(data_source["entity_id_column"])
    pushed = ", ".join(_native_literal(r) for r in raw_ids)
    from_clause = attached.scan(data_source["table"], ScanPushdown(where=f"{col} IN ({pushed})"))
    ts = f"CAST({_quote_ident(data_source['timestamp_column'])} AS TIMESTAMP)"
    val = _quote_ident(data_source["value_column"])
    sql = (
        f"SELECT {col}, max({ts}) AS at, arg_max({val}, {ts}) AS value "
        f"FROM {from_clause} WHERE {_native_in(col, raw_ids)} GROUP BY {col}"
    )
    return from_clause, sql


def build_derived_form_a_query(
    from_clause: str,
    extra_where_sql: str,
    extra_where_params: list[Any],
    timestamp_col: str,
    value_col: str,
    window: str,
    agg: str,
    default: Any,
) -> tuple[str, list[Any]]:
    """A COALESCE(<agg>, default) scalar query over the observation's own
    resolved source, windowed to `now() - window`. `agg` is passed through
    as a raw DuckDB aggregate function name (any DuckDB aggregate fn is
    allowed for Form A, unlike Form B which is restricted to `count`); this
    value comes from compiled YAML, not runtime input.
    """
    ts = f"CAST({_quote_ident(timestamp_col)} AS TIMESTAMP)"
    window_start = datetime.now() - _duration_to_timedelta(window)
    agg_expr, params = _form_a_aggregate(ts, _quote_ident(value_col), agg, window_start)
    params.append(default)

    where_parts = [p for p in (extra_where_sql, f"{ts} >= ?") if p]
    where_clause = f" WHERE {' AND '.join(where_parts)}"
    params.extend(extra_where_params)
    params.append(window_start)

    sql = f"SELECT COALESCE({agg_expr}, ?) AS value FROM {from_clause}{where_clause}"
    return sql, params


def _form_a_aggregate(ts: str, val: str, agg: str, window_start: datetime) -> tuple[str, list[Any]]:
    """The Form A aggregate SQL and its params; regr_slope is per day since the window start."""
    if agg == "regr_slope":
        return f"regr_slope({val}, (epoch({ts}) - epoch(?)) / 86400.0)", [window_start]
    return f"{agg}({val})", []


def build_derived_form_a_per_file_query(
    timestamp_col: str, value_col: str, window: str, agg: str, files: list[str]
) -> tuple[str, list[Any]]:
    """The Form A aggregate for each Parquet file in `files`, as (filename, value) rows; a file
    with no rows in the window has no row (callers use the default)."""
    ts = f"CAST({_quote_ident(timestamp_col)} AS TIMESTAMP)"
    window_start = datetime.now() - _duration_to_timedelta(window)
    agg_expr, params = _form_a_aggregate(ts, _quote_ident(value_col), agg, window_start)
    sql = (
        f"SELECT filename, {agg_expr} AS value "
        f"FROM read_parquet(?, filename = true, union_by_name = true) "
        f"WHERE {ts} >= ? GROUP BY filename"
    )
    return sql, [*params, files, window_start]


def build_derived_form_a_table_batch_query(
    data_source: dict[str, Any], attached: AttachedConnection, raw_ids: list[str], window: str,
    agg: str,
) -> tuple[str, list[Any]]:
    """The Form A aggregate per entity of a table-shaped observation binding, as (raw id, value)
    rows, filtered to `raw_ids` in the source and again in DuckDB."""
    col = _quote_ident(data_source["entity_id_column"])
    pushed = ", ".join(_native_literal(r) for r in raw_ids)
    from_clause = attached.scan(data_source["table"], ScanPushdown(where=f"{col} IN ({pushed})"))
    ts = f"CAST({_quote_ident(data_source['timestamp_column'])} AS TIMESTAMP)"
    window_start = datetime.now() - _duration_to_timedelta(window)
    agg_expr, params = _form_a_aggregate(
        ts, _quote_ident(data_source["value_column"]), agg, window_start
    )
    sql = (
        f"SELECT {col}, {agg_expr} AS value FROM {from_clause} "
        f"WHERE {_native_in(col, raw_ids)} AND {ts} >= ? GROUP BY {col}"
    )
    return sql, [*params, window_start]


WINDOW_STATS = ("avg", "min", "max", "sum", "count")


def _window_stats_select(key: str, val: str) -> str:
    return f"{key}, " + ", ".join(f"{a}({val})" for a in WINDOW_STATS)


def build_window_stats_table_batch_query(
    data_source: dict[str, Any],
    attached: AttachedConnection,
    raw_ids: list[str],
    start: datetime,
    end: datetime,
) -> tuple[str, list[Any]]:
    """(raw id, avg, min, max, sum, count) per entity of a table-shaped observation binding over
    [start, end]. A pushdown source runs the whole GROUP BY itself; others in one DuckDB query."""
    col = _quote_ident(data_source["entity_id_column"])
    ts_col = _quote_ident(data_source["timestamp_column"])
    val = _quote_ident(data_source["value_column"])
    native_where = (
        f"{_native_in(col, raw_ids)} AND {ts_col} >= {_native_literal(start)} "
        f"AND {ts_col} <= {_native_literal(end)}"
    )
    if attached.pushes_down:
        pushed = ScanPushdown(
            select=_window_stats_select(col, val), where=native_where, group_by=col
        )
        return f"SELECT * FROM {attached.scan(data_source['table'], pushed)}", []
    from_clause = attached.scan(data_source["table"], ScanPushdown(where=native_where))
    ts = f"CAST({ts_col} AS TIMESTAMP)"
    sql = (
        f"SELECT {_window_stats_select(col, val)} FROM {from_clause} "
        f"WHERE {_native_in(col, raw_ids)} AND {ts} >= ? AND {ts} <= ? GROUP BY {col}"
    )
    return sql, [start, end]


def build_window_stats_per_file_query(
    timestamp_col: str, value_col: str, files: list[str], start: datetime, end: datetime
) -> tuple[str, list[Any]]:
    """(filename, avg, min, max, sum, count) per Parquet file over [start, end]."""
    ts = f"CAST({_quote_ident(timestamp_col)} AS TIMESTAMP)"
    sql = (
        f"SELECT {_window_stats_select('filename', _quote_ident(value_col))} "
        f"FROM read_parquet(?, filename = true, union_by_name = true) "
        f"WHERE {ts} >= ? AND {ts} <= ? GROUP BY filename"
    )
    return sql, [files, start, end]


def build_derived_form_b_query(
    attached: AttachedConnection,
    other_source_table: str,
    fk_column: str,
    raw_fk_value: str,
    occurred_at_sql: str | None,
    filter_sql: str,
    window: str | None,
    default: Any,
    agg: str = "count",
    value_sql: str | None = None,
) -> tuple[str, list[Any]]:
    """Aggregate of the other EntityType's rows whose FK points at this entity,
    within `window` (if any) and matching `filter_sql`: COUNT(*), or
    SUM/AVG/MIN/MAX of `value_sql`. `occurred_at_sql`/`filter_sql`/`value_sql`
    are already-resolved column SQL.

    The FK predicate is pushed into the source (only this entity's related rows
    transfer); the outer WHERE re-applies it, so non-pushdown connections are
    unchanged.
    """
    fk = _quote_ident(fk_column)
    other_from_clause = attached.scan(
        other_source_table, ScanPushdown(where=f"{fk} = {_native_literal(raw_fk_value)}")
    )
    where_parts = [f"{fk} = ?"]
    params: list[Any] = [default, raw_fk_value]
    if window is not None:
        where_parts.append(f"CAST({occurred_at_sql} AS TIMESTAMP) >= ?")
        params.append(datetime.now() - _duration_to_timedelta(window))
    if filter_sql:
        where_parts.append(f"({filter_sql})")
    measure = "COUNT(*)" if agg == "count" else f"{agg.upper()}({value_sql})"
    sql = (
        f"SELECT COALESCE({measure}, ?) AS value FROM {other_from_clause} "
        f"WHERE {' AND '.join(where_parts)}"
    )
    return sql, params


def build_derived_form_b_grouped_query(
    attached: AttachedConnection,
    other_source_table: str,
    fk_column: str,
    occurred_at_sql: str | None,
    filter_sql: str,
    window: str | None,
    agg: str = "count",
    value_sql: str | None = None,
    fk_values: list[str] | None = None,
) -> tuple[str, list[Any]]:
    """The Form B aggregate for every FK value at once (one scan), as (fk, value) rows;
    `fk_values` limits it to those, pushed into the source."""
    fk = _quote_ident(fk_column)
    where_parts = [f"{fk} IS NOT NULL"]
    params: list[Any] = []
    pushdown = None
    if fk_values is not None:
        pushed = ", ".join(_native_literal(v) for v in fk_values) or "NULL"
        pushdown = ScanPushdown(where=f"{fk} IN ({pushed})")
        where_parts.append(f"CAST({fk} AS VARCHAR) IN ({pushed})")
    if window is not None:
        where_parts.append(f"CAST({occurred_at_sql} AS TIMESTAMP) >= ?")
        params.append(datetime.now() - _duration_to_timedelta(window))
    if filter_sql:
        where_parts.append(f"({filter_sql})")
    measure = "COUNT(*)" if agg == "count" else f"{agg.upper()}({value_sql})"
    sql = (
        f"SELECT CAST({fk} AS VARCHAR) AS fk, {measure} AS value "
        f"FROM {attached.scan(other_source_table, pushdown)} "
        f"WHERE {' AND '.join(where_parts)} GROUP BY {fk}"
    )
    return sql, params


def substitute_field_paths(text: str, column_mapping: dict[str, Any]) -> str:
    """Replaces declared identity./state. field-path tokens in `text`
    (Form B's `filter:`) with their real, quoted column SQL — turns
    "identity.event_type = 'fault'" into real SQL against the actual
    column names. Longest-key-first so a longer declared path isn't
    partially clobbered by a shorter one that's a prefix of it. Bounded
    to compile-time-known paths only (column_mapping's own keys) — not
    open-ended SQL construction.
    """
    result = text
    for path in sorted(column_mapping, key=len, reverse=True):
        result = result.replace(path, column_sql(column_mapping[path]))
    return result


def build_derived_combine_query(input_values: dict[str, Any], expr: str) -> tuple[str, list[Any]]:
    """WITH inputs AS (SELECT ? AS name1, ? AS name2, ...) SELECT (expr) —
    evaluates the combine expression with the real input values bound.
    """
    cols = ", ".join(f"? AS {_quote_ident(name)}" for name in input_values)
    sql = f"WITH inputs AS (SELECT {cols}) SELECT ({expr}) AS value FROM inputs"
    return sql, list(input_values.values())


def build_derived_combine_batch_query(
    names: list[str], rows: list[list[Any]], expr: str
) -> tuple[str, list[Any]]:
    """build_derived_combine_query for many entities: each row is [key, *input values in
    `names` order]; returns (key, value) rows."""
    cols = ", ".join(_quote_ident(n) for n in ["__key", *names])
    marks = ", ".join("(" + ", ".join("?" for _ in row) + ")" for row in rows)
    sql = f"WITH inputs({cols}) AS (VALUES {marks}) SELECT __key, ({expr}) AS value FROM inputs"
    return sql, [v for row in rows for v in row]


def build_entity_history_query(
    binding: PrimaryBinding,
    attached: AttachedConnection,
    projection: list[str],
    grain: str,
    from_: datetime,
    to: datetime,
    raw_id: str,
) -> tuple[str, list[Any]]:
    """A generated calendar series LEFT JOINed once (not correlated) against
    the SCD2-versioned table — one query, not one get_entity(at=...) call
    per grain point. Caller must have already confirmed the binding is
    versioned (valid_from_column/valid_to_column both set); mirrors
    build_temporal_clause's own precondition but as an assert here since
    the TemporalError check happens once, up front, in engine.py.
    """
    if grain not in _GRAIN_INTERVAL_UNIT:
        raise ValueError(f"grain must be one of {sorted(_GRAIN_INTERVAL_UNIT)}, got {grain!r}")
    assert binding.valid_from_column is not None
    assert binding.valid_to_column is not None

    unit = _GRAIN_INTERVAL_UNIT[grain]
    select_list = build_select_list(binding, projection)
    id_col = _quote_ident(binding.id_column)
    scanned = attached.scan(
        binding.source_table, ScanPushdown(where=f"{id_col} = {_native_literal(raw_id)}")
    )
    from_clause = f"{scanned} AS v"
    valid_from = _quote_ident(binding.valid_from_column)
    valid_to = _quote_ident(binding.valid_to_column)

    sql = (
        f"WITH calendar AS ("
        f"SELECT unnest(generate_series(?::TIMESTAMP, ?::TIMESTAMP, INTERVAL 1 {unit})) AS at"
        f") "
        f"SELECT calendar.at, {select_list} FROM calendar "
        f"LEFT JOIN {from_clause} "
        f"ON v.{valid_from} <= calendar.at "
        f"AND (v.{valid_to} IS NULL OR v.{valid_to} > calendar.at) "
        f"AND v.{id_col} = ? "
        f"ORDER BY calendar.at"
    )
    return sql, [from_, to, raw_id]
