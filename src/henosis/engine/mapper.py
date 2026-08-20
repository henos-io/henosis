"""Maps DuckDB result rows (from planner.py's queries) into typed
Entity objects. Column names are the dotted aliases build_select_list
produces (e.g. "identity.name", "state.status") plus the fixed "__id__"
alias for the raw id_column value.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from henosis.engine.types import Entity, EntityHistorySnapshot
from henosis.ontology.store import PrimaryBinding


def row_to_entity(
    binding: PrimaryBinding, columns: Sequence[str], row: Sequence[Any]
) -> Entity:
    identity: dict[str, Any] = {}
    state: dict[str, Any] = {}
    spatial: dict[str, Any] = {}
    raw_id: Any = None

    for col_name, value in zip(columns, row, strict=True):
        if col_name == "__id__":
            raw_id = value
            continue
        section, _, name = col_name.partition(".")
        if section == "identity":
            identity[name] = value
        elif section == "state":
            state[name] = value
        elif section == "spatial":
            spatial[name] = value

    return Entity(
        type=binding.entity_type_name,
        id=f"{binding.id_prefix}{raw_id}",
        identity=identity,
        state=state,
        spatial=spatial or None,
    )


def rows_to_entities(
    binding: PrimaryBinding, columns: Sequence[str], rows: Sequence[Sequence[Any]]
) -> list[Entity]:
    return [row_to_entity(binding, columns, row) for row in rows]


def rows_to_history_snapshots(
    columns: Sequence[str], rows: Sequence[Sequence[Any]]
) -> list[EntityHistorySnapshot]:
    """Same dotted-alias convention as row_to_entity, but keyed off
    build_entity_history_query's calendar CTE column ("at") instead of
    "__id__" — the id is constant across the series and lives on
    EntityHistoryResult, not per-snapshot.
    """
    snapshots = []
    for row in rows:
        identity: dict[str, Any] = {}
        state: dict[str, Any] = {}
        spatial: dict[str, Any] = {}
        at: Any = None
        for col_name, value in zip(columns, row, strict=True):
            if col_name == "at":
                at = value
                continue
            section, _, name = col_name.partition(".")
            if section == "identity":
                identity[name] = value
            elif section == "state":
                state[name] = value
            elif section == "spatial":
                spatial[name] = value
        snapshots.append(
            EntityHistorySnapshot(at=at, identity=identity, state=state, spatial=spatial or None)
        )
    return snapshots
