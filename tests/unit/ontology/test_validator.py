"""Cross-document validation tests. Builds EntityType/Entity/Project models
directly (no YAML parsing needed) and wraps them as ParsedDocument, per
CLAUDE.md's guidance to keep these tests focused on validator.py's own
logic rather than re-testing the loader.
"""

from __future__ import annotations

from pathlib import Path

from henosis.ontology.loader import ParsedDocument
from henosis.ontology.models import Entity, EntityType, Project
from henosis.ontology.validator import validate_documents

_DUMMY_PATH = Path("test.yaml")


def _doc(model) -> ParsedDocument:
    return ParsedDocument(source_path=_DUMMY_PATH, doc_index=0, document=model)


def _project(**connections: dict) -> Project:
    return Project.model_validate(
        {"type": "Project", "name": "p", "version": "0.1.0", "connections": connections}
    )


def _et(**kwargs) -> EntityType:
    base = {"type": "EntityType", "name": "Well", "extends": "PhysicalAsset"}
    base.update(kwargs)
    return EntityType.model_validate(base)


def test_valid_project_has_no_issues(sample_project_dir: Path) -> None:
    from henosis.ontology.validator import validate_project

    result = validate_project(sample_project_dir)
    assert result.ok, [i.message for i in result.errors]


def test_extends_chain_dangling_parent() -> None:
    et = _et(extends="NoSuchType")
    result = validate_documents([_doc(et)])
    assert any("does not resolve" in i.message for i in result.errors)


def test_extends_chain_cycle() -> None:
    a = EntityType.model_validate({"type": "EntityType", "name": "A", "extends": "B"})
    b = EntityType.model_validate({"type": "EntityType", "name": "B", "extends": "A"})
    result = validate_documents([_doc(a), _doc(b)])
    assert any("cycle" in i.message for i in result.errors)


def test_entity_type_named_reserved_literal() -> None:
    et = EntityType.model_validate(
        {"type": "EntityType", "name": "Project", "extends": "PhysicalAsset"}
    )
    result = validate_documents([_doc(et)])
    assert any("collides with the reserved" in i.message for i in result.errors)


def test_dangling_connection_reference() -> None:
    project = _project(real_db={"type": "sqlite", "path": "x.db"})
    et = _et(
        data_source={
            "connection": "typo_db",
            "table": "wells",
            "id_column": "id",
            "id_prefix": "well:",
        }
    )
    result = validate_documents([_doc(project), _doc(et)])
    assert any("is not declared in Project.connections" in i.message for i in result.errors)


def test_dangling_relationship_target() -> None:
    et = _et(relationships={"field": {"target": "NoSuchType"}})
    result = validate_documents([_doc(et)])
    assert any("is not a declared EntityType" in i.message for i in result.errors)


def test_relationship_target_abstract_is_warning_not_error() -> None:
    abstract_field = EntityType.model_validate(
        {"type": "EntityType", "name": "Field", "extends": "Location", "abstract": True}
    )
    et = _et(relationships={"field": {"target": "Field"}})
    result = validate_documents([_doc(abstract_field), _doc(et)])
    assert result.ok
    assert any(i.severity == "warning" and "abstract" in i.message for i in result.issues)


def test_derived_from_inverse_not_resolved() -> None:
    et = _et(
        observations={"water_cut": {"value_type": "float"}},
        state={
            "health_index": {
                "value_type": "float",
                "derived_from": {
                    "inputs": {
                        "faults": {
                            "from": "well_events",
                            "filter": "x = 1",
                            "window": "90d",
                            "agg": "count",
                            "default": 0,
                        }
                    },
                    "expr": "100 - faults",
                },
            }
        },
    )
    result = validate_documents([_doc(et)])
    assert any("does not resolve to any other EntityType" in i.message for i in result.errors)


def test_derived_from_inverse_resolves_correctly() -> None:
    well_event = EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "WellEvent",
            "extends": "Event",
            "identity": {"occurred_at": {"type": "datetime", "required": True}},
            "relationships": {"subject": {"target": "Well", "inverse": "well_events"}},
        }
    )
    well = _et(
        observations={"water_cut": {"value_type": "float"}},
        state={
            "health_index": {
                "value_type": "float",
                "derived_from": {
                    "inputs": {
                        "faults": {
                            "from": "well_events",
                            "filter": "x = 1",
                            "window": "90d",
                            "agg": "count",
                            "default": 0,
                        }
                    },
                    "expr": "100 - faults",
                },
            }
        },
    )
    result = validate_documents([_doc(well_event), _doc(well)])
    assert not any("does not resolve to any other EntityType" in i.message for i in result.errors)


def test_derived_from_form_a_observation_not_declared() -> None:
    et = _et(
        observations={"water_cut": {"value_type": "float"}},
        state={
            "health_index": {
                "value_type": "float",
                "derived_from": {
                    "inputs": {
                        "a": {
                            "observation": "nonexistent_property",
                            "window": "30d",
                            "agg": "avg",
                            "default": 0,
                        }
                    },
                    "expr": "100 - a",
                },
            }
        },
    )
    result = validate_documents([_doc(et)])
    assert any("does not name a declared" in i.message for i in result.errors)


def test_derived_from_form_a_observation_resolves_correctly() -> None:
    et = _et(
        observations={"water_cut": {"value_type": "float"}},
        state={
            "health_index": {
                "value_type": "float",
                "derived_from": {
                    "inputs": {
                        "a": {
                            "observation": "water_cut",
                            "window": "30d",
                            "agg": "avg",
                            "default": 0,
                        }
                    },
                    "expr": "100 - a",
                },
            }
        },
    )
    result = validate_documents([_doc(et)])
    assert not any("does not name a declared" in i.message for i in result.errors)


def test_derived_from_form_b_field_agg_needs_field() -> None:
    well_event = EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "WellEvent",
            "extends": "Event",
            "identity": {"occurred_at": {"type": "datetime", "required": True}},
            "relationships": {"subject": {"target": "Well", "inverse": "well_events"}},
        }
    )
    well = _et(
        state={
            "health_index": {
                "value_type": "float",
                "derived_from": {
                    "inputs": {
                        "faults": {
                            "from": "well_events",
                            "filter": "x = 1",
                            "window": "90d",
                            "agg": "avg",
                            "default": 0,
                        }
                    },
                    "expr": "100 - faults",
                },
            }
        },
    )
    result = validate_documents([_doc(well_event), _doc(well)])
    assert any("needs `field:`" in i.message for i in result.errors)

    well.state["health_index"].derived_from.inputs["faults"].field = "identity.duration_h"
    result = validate_documents([_doc(well_event), _doc(well)])
    assert not any("Form B agg" in i.message for i in result.errors)


def test_derived_from_form_b_unknown_agg_rejected() -> None:
    well_event = EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "WellEvent",
            "extends": "Event",
            "identity": {"occurred_at": {"type": "datetime", "required": True}},
            "relationships": {"subject": {"target": "Well", "inverse": "well_events"}},
        }
    )
    well = _et(
        state={
            "n": {
                "value_type": "float",
                "derived_from": {
                    "inputs": {
                        "x": {
                            "from": "well_events",
                            "filter": "",
                            "agg": "median",
                            "field": "identity.duration_h",
                            "default": 0,
                        }
                    },
                    "expr": "x",
                },
            }
        },
    )
    result = validate_documents([_doc(well_event), _doc(well)])
    assert any("is not implemented" in i.message for i in result.errors)


def test_derived_from_form_b_agg_count_is_accepted() -> None:
    well_event = EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "WellEvent",
            "extends": "Event",
            "identity": {"occurred_at": {"type": "datetime", "required": True}},
            "relationships": {"subject": {"target": "Well", "inverse": "well_events"}},
        }
    )
    well = _et(
        state={
            "health_index": {
                "value_type": "float",
                "derived_from": {
                    "inputs": {
                        "faults": {
                            "from": "well_events",
                            "filter": "x = 1",
                            "window": "90d",
                            "agg": "count",
                            "default": 0,
                        }
                    },
                    "expr": "100 - faults",
                },
            }
        },
    )
    result = validate_documents([_doc(well_event), _doc(well)])
    assert not any("is not implemented" in i.message for i in result.errors)


def test_field_path_references_undeclared_property() -> None:
    et = _et(
        identity={"name": {"type": "string"}},
        data_source={
            "connection": "db",
            "table": "wells",
            "id_column": "id",
            "id_prefix": "well:",
            "columns": {"identity.nonexistent": "col"},
        },
    )
    project = _project(db={"type": "sqlite", "path": "x.db"})
    result = validate_documents([_doc(project), _doc(et)])
    assert any("does not reference a property" in i.message for i in result.errors)


def test_derived_and_sourced_mutually_exclusive() -> None:
    et = _et(
        observations={"water_cut": {"value_type": "float"}},
        state={
            "health_index": {
                "value_type": "float",
                "derived_from": {
                    "inputs": {
                        "a": {
                            "observation": "water_cut",
                            "window": "30d",
                            "agg": "avg",
                            "default": 0,
                        }
                    },
                    "expr": "100 - a",
                },
            }
        },
        data_source={
            "connection": "db",
            "table": "wells",
            "id_column": "id",
            "id_prefix": "well:",
            "columns": {"state.health_index": "health_index_col"},
        },
    )
    project = _project(db={"type": "sqlite", "path": "x.db"})
    result = validate_documents([_doc(project), _doc(et)])
    assert any("mutually exclusive" in i.message for i in result.errors)


def test_entity_type_reference_dangling() -> None:
    entity = Entity.model_validate({"type": "NoSuchType", "id": "x:1", "identity": {}})
    result = validate_documents([_doc(entity)])
    assert any("is not a declared EntityType" in i.message for i in result.errors)


def test_entity_type_reference_abstract_rejected() -> None:
    abstract_et = EntityType.model_validate(
        {"type": "EntityType", "name": "Field", "extends": "Location", "abstract": True}
    )
    entity = Entity.model_validate({"type": "Field", "id": "field:1", "identity": {}})
    result = validate_documents([_doc(abstract_et), _doc(entity)])
    assert any("cannot be instantiated" in i.message for i in result.errors)


def test_entity_temporal_relationship_requires_valid_from() -> None:
    operator = EntityType.model_validate(
        {"type": "EntityType", "name": "Operator", "extends": "Actor"}
    )
    well_et = _et(relationships={"operator": {"target": "Operator", "temporal": True}})
    entity = Entity.model_validate(
        {
            "type": "Well",
            "id": "well:1",
            "relationships": {"operator": [{"target": "operator:1"}]},
        }
    )
    result = validate_documents([_doc(operator), _doc(well_et), _doc(entity)])
    assert any("requires `valid_from`" in i.message for i in result.errors)


def test_entity_relationship_name_not_declared() -> None:
    well_et = _et()
    entity = Entity.model_validate(
        {"type": "Well", "id": "well:1", "relationships": {"nonexistent_rel": [{"target": "x:1"}]}}
    )
    result = validate_documents([_doc(well_et), _doc(entity)])
    assert any("is not declared on EntityType" in i.message for i in result.errors)


def test_literal_credential_produces_warning() -> None:
    project = _project(db={"type": "postgres", "host": "x", "password": "hunter2"})
    result = validate_documents([_doc(project)])
    assert any(i.severity == "warning" and "literal credential" in i.message for i in result.issues)


def test_templated_credential_produces_no_warning() -> None:
    project = _project(db={"type": "postgres", "host": "x", "password": "${DB_PASSWORD}"})
    result = validate_documents([_doc(project)])
    assert not any("literal credential" in i.message for i in result.issues)


def test_auth_scheme_field_not_flagged_as_credential() -> None:
    project = _project(db={"type": "pi_web_api", "url": "https://x", "auth": "kerberos"})
    result = validate_documents([_doc(project)])
    assert not any("literal credential" in i.message for i in result.issues)


def test_duplicate_id_prefix_is_error() -> None:
    well = _et(
        data_source={
            "connection": "db",
            "table": "wells",
            "id_column": "id",
            "id_prefix": "asset:",
        }
    )
    pump = EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "Pump",
            "extends": "PhysicalAsset",
            "data_source": {
                "connection": "db",
                "table": "pumps",
                "id_column": "id",
                "id_prefix": "asset:",
            },
        }
    )
    project = _project(db={"type": "sqlite", "path": "x.db"})
    result = validate_documents([_doc(project), _doc(well), _doc(pump)])
    assert any(
        i.severity == "error" and "must be unique across EntityTypes" in i.message
        for i in result.errors
    )
