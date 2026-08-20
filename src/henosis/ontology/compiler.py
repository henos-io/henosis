"""Compiles validated Project/EntityType models into ontology.duckdb.

Pure mapping — this module contains zero SQL. All DuckDB access goes
through store.py's insert_* functions, wrapped here in one
BEGIN/COMMIT/ROLLBACK transaction so a failure partway through never
leaves ontology.duckdb in a half-rebuilt state (verified empirically that
DuckDB's transaction rollback restores prior state correctly across mixed
DDL+DML).

Scope: ontology tables only. Entity instances and their relationships are
not touched here — Entity documents aren't stored in ontology.duckdb at
all, and loading their relationships into the graph tables is henosis
sync's job, not compile's.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from henosis.ontology import store
from henosis.ontology.models import (
    Action,
    ActionDecl,
    Connection,
    EntityDataSource,
    EntityType,
    ExprColumn,
    Project,
    SectionOverrideDataSource,
    SimpleRelBinding,
    ViaTableRelBinding,
)


@dataclass(frozen=True)
class CompileResult:
    ontology_path: Path
    n_connections: int
    n_entity_types: int
    n_properties: int
    n_relationship_types: int
    n_data_source_bindings: int


def compile_project(
    project: Project,
    entity_types: dict[str, EntityType],
    ontology_path: Path,
    actions: list[Action] | None = None,
) -> CompileResult:
    con = store.open_store(ontology_path)
    try:
        con.execute("BEGIN TRANSACTION")
        try:
            store.rebuild_ontology_schema(con)
            n_conn = _compile_connections(con, project)
            _compile_project_settings(con, project)
            n_et, n_prop, n_rel, n_ds = _compile_entity_types(con, entity_types)
            _compile_top_level_actions(con, actions or [])
            store.ensure_sync_and_graph_tables(con)
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
    finally:
        con.close()
    return CompileResult(
        ontology_path=ontology_path,
        n_connections=n_conn,
        n_entity_types=n_et,
        n_properties=n_prop,
        n_relationship_types=n_rel,
        n_data_source_bindings=n_ds,
    )


def connection_config(conn: Connection) -> dict[str, Any]:
    """The `Connection` model -> plain config dict adapter, shared with
    `ontology/probe.py`'s compile-time attach path so probe-time and
    runtime (`store.list_connections`) configs are guaranteed identical
    in shape, not just similar."""
    # connection_type has its own column — don't duplicate `type` in config.
    return conn.model_dump(mode="json", exclude={"type"}, exclude_none=True)


def _compile_connections(con, project: Project) -> int:
    for name, conn in project.connections.items():
        store.insert_connection(
            con,
            store.ConnectionRow(
                name=name,
                connection_type=conn.type.value,
                config=connection_config(conn),
            ),
        )
    return len(project.connections)


def _compile_project_settings(con, project: Project) -> None:
    vault = project.security.vault
    store.insert_project_settings(
        con,
        store.ProjectSettingsRow(
            secrets_backend=project.security.secrets_backend.value,
            vault_address=vault.address if vault is not None else None,
            vault_token=vault.token if vault is not None else None,
        ),
    )


def _serialize_column_mapping(columns: dict[str, str | ExprColumn]) -> dict[str, Any]:
    return {
        path: (value if isinstance(value, str) else value.model_dump(exclude_none=True))
        for path, value in columns.items()
    }


def _serialize_relationship_mapping(
    relationships: dict[str, SimpleRelBinding | ViaTableRelBinding],
) -> dict[str, Any]:
    return {
        name: binding.model_dump(mode="json", exclude_none=True)
        for name, binding in relationships.items()
    }


def _compile_entity_types(
    con, entity_types: dict[str, EntityType]
) -> tuple[int, int, int, int]:
    n_prop = 0
    n_rel = 0
    n_ds = 0

    for name, et in entity_types.items():
        store.insert_entity_type(
            con,
            store.EntityTypeRow(
                name=name,
                extends=et.extends,
                abstract=et.abstract,
                description=et.description,
            ),
        )

    for et in entity_types.values():
        n_prop += _compile_identity_properties(con, et)
        n_prop += _compile_state_properties(con, et)
        n_prop += _compile_observation_properties(con, et)
        _compile_spatial(con, et)
        _compile_lifecycle(con, et)
        _compile_documents(con, et)
        _compile_actions(con, et)
        n_rel += _compile_relationship_types(con, et)
        n_ds += _compile_data_sources(con, et)

    return len(entity_types), n_prop, n_rel, n_ds


def _compile_identity_properties(con, et: EntityType) -> int:
    for prop_name, prop in et.identity.items():
        store.insert_entity_property(
            con,
            store.EntityPropertyRow(
                entity_type_name=et.name,
                section="identity",
                name=prop_name,
                value_type=prop.type.value,
                required=prop.required,
                unique_prop=prop.unique,
                unit=prop.unit,
                enum_values=prop.values,
                description=prop.description,
            ),
        )
    return len(et.identity)


def _compile_state_properties(con, et: EntityType) -> int:
    for prop_name, prop in et.state.items():
        derived_from = (
            prop.derived_from.model_dump(mode="json", by_alias=True, exclude_none=True)
            if prop.derived_from is not None
            else None
        )
        store.insert_entity_property(
            con,
            store.EntityPropertyRow(
                entity_type_name=et.name,
                section="state",
                name=prop_name,
                value_type=prop.value_type.value,
                enum_values=prop.values,
                derived_from=derived_from,
                description=prop.description,
            ),
        )
    return len(et.state)


def _compile_observation_properties(con, et: EntityType) -> int:
    for prop_name, prop in et.observations.items():
        data_source = (
            prop.data_source.model_dump(mode="json", exclude_none=True)
            if prop.data_source is not None
            else None
        )
        range_min, range_max = (
            (prop.range[0], prop.range[1]) if prop.range is not None else (None, None)
        )
        store.insert_entity_property(
            con,
            store.EntityPropertyRow(
                entity_type_name=et.name,
                section="observations",
                name=prop_name,
                value_type=prop.value_type,
                unit=prop.unit,
                crs=prop.crs,
                range_min=range_min,
                range_max=range_max,
                data_source=data_source,
                description=prop.description,
            ),
        )
    return len(et.observations)


def _compile_spatial(con, et: EntityType) -> None:
    if et.spatial is not None:
        store.insert_entity_spatial(
            con,
            store.EntitySpatialRow(
                entity_type_name=et.name,
                geometry=et.spatial.geometry.value,
                frame=et.spatial.frame.value,
                crs=et.spatial.crs,
                frame_of=et.spatial.frame_of,
            ),
        )


def _compile_lifecycle(con, et: EntityType) -> None:
    if et.lifecycle is not None:
        store.insert_entity_lifecycle(
            con,
            store.EntityLifecycleRow(
                entity_type_name=et.name,
                tracked=et.lifecycle.tracked,
                states=et.lifecycle.states,
            ),
        )


def _compile_documents(con, et: EntityType) -> None:
    for doc_name, doc in et.documents.items():
        store.insert_entity_document(
            con,
            store.EntityDocumentRow(
                entity_type_name=et.name,
                name=doc_name,
                media_type=doc.media_type,
                cardinality=doc.cardinality.value,
                data_source=(
                    None
                    if doc.data_source is None
                    else doc.data_source.model_dump(mode="json", exclude_none=True)
                ),
            ),
        )


def _action_row(
    name: str,
    action: ActionDecl,
    *,
    owner_type: str | None,
    subject_target: list[str] | None,
    subject_required: bool,
) -> store.ActionRow:
    return store.ActionRow(
        name=name,
        owner_type=owner_type,
        subject_target=subject_target,
        subject_required=subject_required,
        label=action.label,
        description=action.description,
        parameters={
            p_name: p.model_dump(mode="json", exclude_none=True)
            for p_name, p in action.parameters.items()
        },
        # by_alias so Form B's `from` field serialises under its YAML key,
        # matching how derived_from inputs are stored.
        inputs={
            i_name: spec.model_dump(mode="json", by_alias=True, exclude_none=True)
            for i_name, spec in action.inputs.items()
        },
        data_source=action.data_source.model_dump(mode="json", exclude_none=True),
    )


def _compile_actions(con, et: EntityType) -> None:
    """Entity-scoped `actions:`. The subject *desugars* to the owning type: an
    action with no `subject:` block acts on an instance of `et`; one with an
    explicit block may override the target (a polymorphic subject declared
    under a home type)."""
    for action_name, action in et.actions.items():
        if action.subject is None:
            subject_target: list[str] | None = [et.name]
            subject_required = True
        else:
            targets = action.subject.target_types()
            subject_target = targets or None  # [] (target: None) → any concrete type
            subject_required = action.subject.required
        store.insert_action(
            con,
            _action_row(
                action_name,
                action,
                owner_type=et.name,
                subject_target=subject_target,
                subject_required=subject_required,
            ),
        )


def _compile_top_level_actions(con, actions: list[Action]) -> None:
    """Top-level `Action` resources — no owning type. A missing `subject:`
    block is a subject-less global verb (required=False, no target)."""
    for action in actions:
        if action.subject is None:
            subject_target: list[str] | None = None
            subject_required = False
        else:
            targets = action.subject.target_types()
            subject_target = targets or None
            subject_required = action.subject.required
        store.insert_action(
            con,
            _action_row(
                action.name,
                action,
                owner_type=None,
                subject_target=subject_target,
                subject_required=subject_required,
            ),
        )


def _compile_relationship_types(con, et: EntityType) -> int:
    for rel_name, rel in et.relationships.items():
        store.insert_relationship_type(
            con,
            store.RelationshipTypeRow(
                entity_type_name=et.name,
                name=rel_name,
                target_type=rel.targets[0],
                target_types=tuple(rel.targets) if rel.is_polymorphic else None,
                cardinality=rel.cardinality.value,
                temporal=rel.temporal,
                inverse=rel.inverse,
                kind=rel.kind,
                pose=rel.pose,
                description=rel.description,
            ),
        )
    return len(et.relationships)


def _compile_data_sources(con, et: EntityType) -> int:
    n = 0
    for section, binding in et.iter_data_sources():
        column_mapping = _serialize_column_mapping(binding.columns)
        if isinstance(binding, EntityDataSource):
            # A rest binding has no `table`; its collection path is the stable
            # key the engine registers the fetched in-memory view under and the
            # planner's from_clause looks up (source_table). See store.py's
            # entity_data_sources.rest column + connectors/rest.py.
            rest = binding.rest or {}
            source_table = binding.table if binding.table is not None else rest["collection"]
            store.insert_entity_data_source(
                con,
                store.EntityDataSourceRow(
                    entity_type_name=et.name,
                    section=section,
                    connection_name=binding.connection,
                    source_table=source_table,
                    id_column=binding.id_column,
                    id_prefix=binding.id_prefix,
                    column_mapping=column_mapping,
                    relationship_mapping=_serialize_relationship_mapping(binding.relationships),
                    valid_from_column=binding.valid_from_column,
                    valid_to_column=binding.valid_to_column,
                    rest=binding.rest,
                ),
            )
        else:  # SectionOverrideDataSource — no id_column/id_prefix/relationships
            assert isinstance(binding, SectionOverrideDataSource)
            store.insert_entity_data_source(
                con,
                store.EntityDataSourceRow(
                    entity_type_name=et.name,
                    section=section,
                    connection_name=binding.connection,
                    source_table=binding.table,
                    join_on=binding.join_on,
                    column_mapping=column_mapping,
                    relationship_mapping={},
                ),
            )
        n += 1
    return n
