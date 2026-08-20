from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from henosis.ontology import store
from henosis.ontology.compiler import compile_project
from henosis.ontology.models import EntityType, Project


def _project(**connections: dict) -> Project:
    return Project.model_validate(
        {"type": "Project", "name": "p", "version": "0.1.0", "connections": connections}
    )


def _et(**kwargs) -> EntityType:
    base = {"type": "EntityType", "name": "Well", "extends": "PhysicalAsset"}
    base.update(kwargs)
    return EntityType.model_validate(base)


def test_compile_minimal_project(tmp_path: Path) -> None:
    project = _project(db={"type": "sqlite", "path": "x.db"})
    et = _et(
        identity={"name": {"type": "string", "required": True}},
        data_source={
            "connection": "db",
            "table": "wells",
            "id_column": "id",
            "id_prefix": "well:",
            "columns": {"identity.name": "name"},
        },
    )
    result = compile_project(project, {"Well": et}, store.default_ontology_path(tmp_path))
    assert result.n_connections == 1
    assert result.n_entity_types == 1
    assert result.n_properties == 1
    assert result.n_data_source_bindings == 1


def test_derived_from_form_b_from_key_round_trips(tmp_path: Path) -> None:
    """The key regression test for the from_/from alias landmine."""
    project = _project(db={"type": "sqlite", "path": "x.db"})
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
    ontology_path = store.default_ontology_path(tmp_path)
    compile_project(project, {"Well": et}, ontology_path)

    con = store.open_store(ontology_path, read_only=True)
    props = store.list_properties(con, "Well")
    health = next(p for p in props if p.name == "health_index")
    assert "from" in health.derived_from["inputs"]["faults"]
    assert "from_" not in health.derived_from["inputs"]["faults"]
    con.close()


def test_geometry_observation_crs_round_trips(tmp_path: Path) -> None:
    project = _project(mqtt={"type": "postgres", "host": "x"})
    et = _et(observations={"position": {"value_type": "geometry"}})
    ontology_path = store.default_ontology_path(tmp_path)
    compile_project(project, {"Well": et}, ontology_path)

    con = store.open_store(ontology_path, read_only=True)
    prop = store.get_property(con, "Well", "observations", "position")
    con.close()
    assert prop is not None
    assert prop.value_type == "geometry"
    assert prop.crs == "EPSG:4326"


def test_table_shaped_observation_round_trips(tmp_path: Path) -> None:
    project = _project(db={"type": "postgres", "host": "x"})
    et = _et(
        observations={
            "pressure": {
                "value_type": "float",
                "data_source": {
                    "connection": "db",
                    "table": "sensor_readings",
                    "entity_id_column": "well_id",
                    "timestamp_column": "t",
                    "value_column": "v",
                },
            }
        }
    )
    ontology_path = store.default_ontology_path(tmp_path)
    compile_project(project, {"Well": et}, ontology_path)

    con = store.open_store(ontology_path, read_only=True)
    prop = store.get_property(con, "Well", "observations", "pressure")
    con.close()
    assert prop is not None
    assert prop.data_source == {
        "connection": "db",
        "table": "sensor_readings",
        "entity_id_column": "well_id",
        "timestamp_column": "t",
        "value_column": "v",
    }


def test_column_mapping_mixed_bare_and_expr_round_trips(tmp_path: Path) -> None:
    project = _project(db={"type": "sqlite", "path": "x.db"})
    et = _et(
        identity={"name": {"type": "string"}, "depth_m": {"type": "float"}},
        data_source={
            "connection": "db",
            "table": "wells",
            "id_column": "id",
            "id_prefix": "well:",
            "columns": {
                "identity.name": "name",
                "identity.depth_m": {"expr": "depth_ft * 0.3048"},
            },
        },
    )
    ontology_path = store.default_ontology_path(tmp_path)
    compile_project(project, {"Well": et}, ontology_path)

    con = store.open_store(ontology_path, read_only=True)
    binding = store.resolve_entity_type(con, "Well")
    assert binding.column_mapping == {
        "identity.name": "name",
        "identity.depth_m": {"expr": "depth_ft * 0.3048"},
    }
    con.close()


def test_relationship_mapping_mixed_bindings_round_trip(tmp_path: Path) -> None:
    project = _project(db={"type": "sqlite", "path": "x.db"})
    et = _et(
        relationships={
            "field": {"target": "Field"},
            "connected_pipeline": {"target": "Pipeline"},
        },
        data_source={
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
    )
    ontology_path = store.default_ontology_path(tmp_path)
    compile_project(project, {"Well": et}, ontology_path)

    con = store.open_store(ontology_path, read_only=True)
    binding = store.resolve_entity_type(con, "Well")
    rm = binding.relationship_mapping
    assert rm["field"] == {"column": "field_id", "id_prefix": "field:"}
    assert "valid_from_column" not in rm["field"]  # exclude_none dropped it
    assert rm["connected_pipeline"] == {
        "via_table": "links",
        "via_from_column": "well_id",
        "via_to_column": "pipeline_id",
        "via_from_prefix": "well:",
        "via_to_prefix": "pipeline:",
    }
    con.close()


def test_spatial_override_produces_two_rows(tmp_path: Path) -> None:
    project = _project(
        db={"type": "sqlite", "path": "x.db"}, gis={"type": "sqlite", "path": "gis.db"}
    )
    et = _et(
        spatial={"geometry": "point"},
        data_source={
            "connection": "db",
            "table": "wells",
            "id_column": "id",
            "id_prefix": "well:",
            "spatial": {"connection": "gis", "table": "well_geoms", "join_on": "well_id"},
        },
    )
    ontology_path = store.default_ontology_path(tmp_path)
    compile_project(project, {"Well": et}, ontology_path)

    con = store.open_store(ontology_path, read_only=True)
    overrides = store.resolve_section_overrides(con, "Well")
    assert len(overrides) == 1
    override = overrides[0]
    assert override.section == "spatial"
    assert override.connection_name == "gis"
    assert override.join_on == "well_id"

    row = con.execute(
        "SELECT id_column, id_prefix, relationship_mapping FROM entity_data_sources "
        "WHERE entity_type_name = 'Well' AND section = 'spatial'"
    ).fetchone()
    assert row == (None, None, "{}")
    con.close()


def test_no_data_source_produces_zero_rows(tmp_path: Path) -> None:
    project = _project()
    et = _et(identity={"code": {"type": "string"}})  # no data_source at all
    ontology_path = store.default_ontology_path(tmp_path)
    result = compile_project(project, {"Well": et}, ontology_path)
    assert result.n_data_source_bindings == 0

    con = store.open_store(ontology_path, read_only=True)
    assert store.resolve_entity_type(con, "Well") is None
    con.close()


def test_observation_with_no_data_source_still_produces_property_row(tmp_path: Path) -> None:
    project = _project()
    et = _et(observations={"water_cut": {"value_type": "float"}})  # no data_source
    ontology_path = store.default_ontology_path(tmp_path)
    compile_project(project, {"Well": et}, ontology_path)

    con = store.open_store(ontology_path, read_only=True)
    props = store.list_properties(con, "Well")
    assert len(props) == 1
    assert props[0].name == "water_cut"
    assert props[0].data_source is None
    con.close()


def test_recompile_twice_succeeds_with_matching_counts(tmp_path: Path) -> None:
    project = _project(db={"type": "sqlite", "path": "x.db"})
    et = _et(identity={"name": {"type": "string"}})
    ontology_path = store.default_ontology_path(tmp_path)
    r1 = compile_project(project, {"Well": et}, ontology_path)
    r2 = compile_project(project, {"Well": et}, ontology_path)
    assert r1.n_entity_types == r2.n_entity_types == 1
    assert r1.n_properties == r2.n_properties == 1


def test_failed_recompile_rolls_back_to_prior_state(tmp_path: Path) -> None:
    """A failure partway through must not leave ontology.duckdb corrupted —
    verified against a *prior successful compile*, not an empty file,
    since rolling back a first-ever compile would also roll back the
    CREATE TABLE statements themselves (nothing to query at all)."""
    project = _project(db={"type": "sqlite", "path": "x.db"})
    et = _et(identity={"name": {"type": "string"}})
    ontology_path = store.default_ontology_path(tmp_path)

    compile_project(project, {"Well": et}, ontology_path)  # succeeds

    with patch("henosis.ontology.store.insert_entity_type", side_effect=RuntimeError("boom")):
        with pytest.raises(RuntimeError):
            compile_project(project, {"Well": et}, ontology_path)

    # Prior successful compile's data must be untouched by the failed retry.
    con = store.open_store(ontology_path, read_only=True)
    assert [c.name for c in store.list_connections(con)] == ["db"]
    binding = store.resolve_entity_type(con, "Well")
    assert binding is None  # this Well has no data_source in this test
    assert con.execute("SELECT count(*) FROM entity_types").fetchone() == (1,)
    con.close()
