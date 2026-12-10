from __future__ import annotations

import pytest
from pydantic import ValidationError

from henosis.ontology.models import (
    Entity,
    EntityType,
    ExprColumn,
    Project,
    SimpleRelBinding,
    ViaTableRelBinding,
)


def test_project_parses_minimal() -> None:
    project = Project.model_validate(
        {
            "type": "Project",
            "name": "my_project",
            "version": "0.1.0",
            "connections": {"db": {"type": "sqlite", "path": "data.db"}},
        }
    )
    assert project.name == "my_project"
    assert project.connections["db"].type.value == "sqlite"


def test_project_rejects_non_snake_case_name() -> None:
    with pytest.raises(ValidationError):
        Project.model_validate({"type": "Project", "name": "MyProject", "version": "0.1.0"})


def test_project_rejects_bad_semver() -> None:
    with pytest.raises(ValidationError):
        Project.model_validate({"type": "Project", "name": "p", "version": "not-a-version"})


def test_project_rejects_unknown_field() -> None:
    with pytest.raises(ValidationError):
        Project.model_validate({"type": "Project", "name": "p", "version": "0.1.0", "bogus": 1})


def test_connection_allows_extra_type_specific_params() -> None:
    project = Project.model_validate(
        {
            "type": "Project",
            "name": "p",
            "version": "0.1.0",
            "connections": {"db": {"type": "postgres", "host": "x", "port": 5432, "user": "u"}},
        }
    )
    assert project.connections["db"].model_extra == {"port": 5432, "user": "u"}


def test_entity_type_minimal() -> None:
    et = EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "Well",
            "extends": "PhysicalAsset",
            "identity": {"name": {"type": "string", "required": True}},
        }
    )
    assert et.name == "Well"


def test_entity_type_enum_requires_values() -> None:
    with pytest.raises(ValidationError):
        EntityType.model_validate(
            {
                "type": "EntityType",
                "name": "Well",
                "extends": "PhysicalAsset",
                "identity": {"status": {"type": "enum"}},
            }
        )


def test_entity_type_rejects_reserved_property_name() -> None:
    with pytest.raises(ValidationError):
        EntityType.model_validate(
            {
                "type": "EntityType",
                "name": "Well",
                "extends": "PhysicalAsset",
                "identity": {"id": {"type": "string"}},
            }
        )


def test_column_mapping_bare_string_vs_expr() -> None:
    et = EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "Well",
            "extends": "PhysicalAsset",
            "identity": {"name": {"type": "string"}, "depth_m": {"type": "float"}},
            "data_source": {
                "connection": "db",
                "table": "wells",
                "id_column": "id",
                "id_prefix": "well:",
                "columns": {
                    "identity.name": "name",
                    "identity.depth_m": {"expr": "depth_ft * 0.3048"},
                },
            },
        }
    )
    assert et.data_source.columns["identity.name"] == "name"
    assert isinstance(et.data_source.columns["identity.depth_m"], ExprColumn)


def test_column_mapping_rejects_dict_without_expr_key() -> None:
    with pytest.raises(ValidationError):
        EntityType.model_validate(
            {
                "type": "EntityType",
                "name": "Well",
                "extends": "PhysicalAsset",
                "identity": {"name": {"type": "string"}},
                "data_source": {
                    "connection": "db",
                    "table": "wells",
                    "id_column": "id",
                    "id_prefix": "well:",
                    "columns": {"identity.name": {"typo_key": "name"}},
                },
            }
        )


def test_relationship_binding_simple_vs_via_table() -> None:
    et = EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "Well",
            "extends": "PhysicalAsset",
            "relationships": {
                "field": {"target": "Field"},
                "connected_pipeline": {"target": "Pipeline"},
            },
            "data_source": {
                "connection": "db",
                "table": "wells",
                "id_column": "id",
                "id_prefix": "well:",
                "relationships": {
                    "field": {"column": "field_id", "id_prefix": "field:"},
                    "connected_pipeline": {
                        "via_table": "links",
                        "via_from_column": "well_id",
                        "via_to_column": "pipeline_id",
                        "via_from_prefix": "well:",
                        "via_to_prefix": "pipeline:",
                    },
                },
            },
        }
    )
    assert isinstance(et.data_source.relationships["field"], SimpleRelBinding)
    assert isinstance(et.data_source.relationships["connected_pipeline"], ViaTableRelBinding)


def test_relationship_binding_rejects_mixed_keys() -> None:
    with pytest.raises(ValidationError, match="cannot mix"):
        EntityType.model_validate(
            {
                "type": "EntityType",
                "name": "Well",
                "extends": "PhysicalAsset",
                "relationships": {"field": {"target": "Field"}},
                "data_source": {
                    "connection": "db",
                    "table": "wells",
                    "id_column": "id",
                    "id_prefix": "well:",
                    "relationships": {
                        "field": {"column": "field_id", "via_table": "x"},
                    },
                },
            }
        )


def test_derived_from_form_a_vs_form_b() -> None:
    et = EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "Well",
            "extends": "PhysicalAsset",
            "observations": {"water_cut": {"value_type": "float"}},
            "state": {
                "health_index": {
                    "value_type": "float",
                    "derived_from": {
                        "inputs": {
                            "a": {
                                "observation": "water_cut",
                                "window": "30d",
                                "agg": "avg",
                                "default": 0,
                            },
                            "b": {
                                "from": "well_events",
                                "filter": "identity.event_type = 'fault'",
                                "window": "90d",
                                "agg": "count",
                                "default": 0,
                            },
                        },
                        "expr": "100 - a - b",
                    },
                }
            },
        }
    )
    df = et.state["health_index"].derived_from
    assert df.inputs["a"].observation == "water_cut"
    assert df.inputs["b"].from_ == "well_events"


def test_derived_from_input_rejects_both_forms() -> None:
    with pytest.raises(ValidationError, match="exactly one of"):
        EntityType.model_validate(
            {
                "type": "EntityType",
                "name": "Well",
                "extends": "PhysicalAsset",
                "state": {
                    "health_index": {
                        "value_type": "float",
                        "derived_from": {
                            "inputs": {
                                "a": {
                                    "observation": "water_cut",
                                    "from": "well_events",
                                    "window": "30d",
                                    "agg": "avg",
                                    "default": 0,
                                }
                            },
                            "expr": "100 - a",
                        },
                    }
                },
            }
        )


def test_derived_from_window_format_validated() -> None:
    with pytest.raises(ValidationError):
        EntityType.model_validate(
            {
                "type": "EntityType",
                "name": "Well",
                "extends": "PhysicalAsset",
                "observations": {"water_cut": {"value_type": "float"}},
                "state": {
                    "health_index": {
                        "value_type": "float",
                        "derived_from": {
                            "inputs": {
                                "a": {
                                    "observation": "water_cut",
                                    "window": "thirty-days",
                                    "agg": "avg",
                                    "default": 0,
                                }
                            },
                            "expr": "a",
                        },
                    }
                },
            }
        )


def _pipeline_with_derived(inputs: dict, expr: str = "a / b") -> EntityType:
    return EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "Pipeline",
            "extends": "PhysicalAsset",
            "identity": {"mawp_kpa": {"type": "float"}},
            "observations": {"inlet_pressure": {"value_type": "float"}},
            "state": {
                "constraint_ratio": {
                    "value_type": "float",
                    "derived_from": {"inputs": inputs, "expr": expr},
                }
            },
        }
    )


def test_derived_from_form_c_attribute_and_latest() -> None:
    from henosis.ontology.models import DerivedInputFormA, DerivedInputFormC

    et = _pipeline_with_derived(
        {
            "a": {"observation": "inlet_pressure", "agg": "latest", "default": 0},
            "b": {"attribute": "identity.mawp_kpa", "default": 0},
        }
    )
    inputs = et.state["constraint_ratio"].derived_from.inputs
    assert isinstance(inputs["a"], DerivedInputFormA) and inputs["a"].window is None
    assert isinstance(inputs["b"], DerivedInputFormC)


def test_derived_from_window_required_unless_latest() -> None:
    # avg without a window is rejected; latest without a window is fine.
    with pytest.raises(ValidationError, match="window is required"):
        _pipeline_with_derived(
            {"a": {"observation": "inlet_pressure", "agg": "avg", "default": 0}}, expr="a"
        )
    _pipeline_with_derived(
        {"a": {"observation": "inlet_pressure", "agg": "latest", "default": 0}}, expr="a"
    )


def test_derived_from_form_c_bad_attribute_path() -> None:
    with pytest.raises(ValidationError, match="identity.<field>"):
        _pipeline_with_derived(
            {"b": {"attribute": "mawp_kpa", "default": 0}},
            expr="b",  # missing section
        )


@pytest.mark.parametrize(
    "obs_source",
    [
        {
            "connection": "scada",
            "path_template": "{entity_id}/{property}.parquet",
            "timestamp_column": "t",
            "value_column": "v",
        },
        {
            "connection": "postgres_ts",
            "table": "sensor_readings",
            "entity_id_column": "well_id",
            "timestamp_column": "t",
            "value_column": "v",
        },
        {"connection": "pi", "tag_template": "PLANT.{entity_id}.PRESSURE"},
        {
            "connection": "pi",
            "af_database": "Production",
            "af_element_template": "Well",
            "af_id_attribute": "WellID",
            "af_attribute": "Pressure",
        },
        {"connection": "mqtt", "topic_template": "plant/{entity_id}/pressure"},
        {"connection": "mqtt", "topic_template": "plant/{entity_id}/pressure", "retain_hours": 48},
    ],
)
def test_observation_data_source_shapes(obs_source: dict) -> None:
    et = EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "Well",
            "extends": "PhysicalAsset",
            "observations": {"pressure": {"value_type": "float", "data_source": obs_source}},
        }
    )
    assert et.observations["pressure"].data_source is not None


def test_observation_data_source_rejects_mixed_shape_keys() -> None:
    with pytest.raises(ValidationError, match="exactly one binding shape"):
        EntityType.model_validate(
            {
                "type": "EntityType",
                "name": "Well",
                "extends": "PhysicalAsset",
                "observations": {
                    "pressure": {
                        "value_type": "float",
                        "data_source": {
                            "connection": "pi",
                            "tag_template": "X",
                            "path_template": "Y",
                        },
                    }
                },
            }
        )


def test_observation_geometry_defaults_crs() -> None:
    et = EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "Vehicle",
            "extends": "PhysicalAsset",
            "observations": {"position": {"value_type": "geometry"}},
        }
    )
    assert et.observations["position"].crs == "EPSG:4326"


def test_observation_geometry_explicit_crs() -> None:
    et = EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "Vehicle",
            "extends": "PhysicalAsset",
            "observations": {"position": {"value_type": "geometry", "crs": "EPSG:3857"}},
        }
    )
    assert et.observations["position"].crs == "EPSG:3857"


def test_observation_crs_only_valid_for_geometry() -> None:
    with pytest.raises(ValidationError, match="only valid when value_type=geometry"):
        EntityType.model_validate(
            {
                "type": "EntityType",
                "name": "Vehicle",
                "extends": "PhysicalAsset",
                "observations": {"speed": {"value_type": "float", "crs": "EPSG:4326"}},
            }
        )


def test_spatial_geographic_defaults_crs() -> None:
    et = EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "Well",
            "extends": "PhysicalAsset",
            "spatial": {"geometry": "point"},
        }
    )
    assert et.spatial is not None
    assert et.spatial.frame.value == "geographic"
    assert et.spatial.crs == "EPSG:4326"
    assert et.spatial.frame_of is None


def test_spatial_local_frame_requires_frame_of() -> None:
    with pytest.raises(ValidationError, match="frame_of is required"):
        EntityType.model_validate(
            {
                "type": "EntityType",
                "name": "Defect",
                "extends": "Event",
                "spatial": {"geometry": "point", "frame": "local"},
            }
        )


def test_spatial_local_frame_rejects_crs() -> None:
    with pytest.raises(ValidationError, match="crs is not valid"):
        EntityType.model_validate(
            {
                "type": "EntityType",
                "name": "Defect",
                "extends": "Event",
                "spatial": {
                    "geometry": "point",
                    "frame": "local",
                    "frame_of": "asset",
                    "crs": "EPSG:4326",
                },
                "relationships": {"asset": {"target": "Well", "cardinality": "one"}},
            }
        )


def test_spatial_frame_of_only_for_local() -> None:
    with pytest.raises(ValidationError, match="only valid when frame: local"):
        EntityType.model_validate(
            {
                "type": "EntityType",
                "name": "Defect",
                "extends": "Event",
                "spatial": {"geometry": "point", "frame_of": "asset"},
                "relationships": {"asset": {"target": "Well", "cardinality": "one"}},
            }
        )


def test_spatial_frame_of_must_name_declared_relationship() -> None:
    with pytest.raises(ValidationError, match="does not name a declared relationship"):
        EntityType.model_validate(
            {
                "type": "EntityType",
                "name": "Defect",
                "extends": "Event",
                "spatial": {"geometry": "point", "frame": "local", "frame_of": "asset"},
            }
        )


def test_spatial_frame_of_must_be_cardinality_one() -> None:
    with pytest.raises(ValidationError, match="cardinality-one relationship"):
        EntityType.model_validate(
            {
                "type": "EntityType",
                "name": "Defect",
                "extends": "Event",
                "spatial": {"geometry": "point", "frame": "local", "frame_of": "asset"},
                "relationships": {"asset": {"target": "Well", "cardinality": "many"}},
            }
        )


def test_spatial_local_frame_valid() -> None:
    et = EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "Defect",
            "extends": "Event",
            "spatial": {"geometry": "point", "frame": "local", "frame_of": "asset"},
            "relationships": {"asset": {"target": "Well", "cardinality": "one"}},
        }
    )
    assert et.spatial is not None
    assert et.spatial.frame.value == "local"
    assert et.spatial.crs is None
    assert et.spatial.frame_of == "asset"


def test_entity_minimal() -> None:
    entity = Entity.model_validate(
        {
            "type": "Field",
            "id": "field:north-basin",
            "identity": {"code": "NB", "name": "North Basin"},
        }
    )
    assert entity.id == "field:north-basin"


def test_entity_rejects_bad_id_shape() -> None:
    with pytest.raises(ValidationError):
        Entity.model_validate({"type": "Field", "id": "not-prefixed", "identity": {}})


def test_entity_relationship_requires_valid_from_when_temporal_in_wire_shape() -> None:
    # Model-level: valid_from is optional on RelationshipInstance itself
    # (whether it's *required* depends on the target EntityType's declared
    # `temporal`, which is a cross-document check — see validator.py).
    entity = Entity.model_validate(
        {
            "type": "Well",
            "id": "well:1",
            "relationships": {
                "operator": [{"target": "operator:acme", "valid_from": "2020-01-01T00:00:00"}]
            },
        }
    )
    assert entity.relationships["operator"][0].target == "operator:acme"
