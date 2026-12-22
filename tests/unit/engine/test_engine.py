from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
import pytest

from henosis.engine.engine import HenosisEngine
from henosis.engine.types import (
    ConnectorError,
    DocumentNotFound,
    EntityFilters,
    EntityNotFound,
    FieldNotFound,
    FieldNotSupported,
    HenosisError,
    TemporalError,
    TraversalError,
    TypeNotFound,
)
from henosis.ontology import store
from henosis.ontology.compiler import compile_project
from henosis.ontology.models import EntityType, Project

# A fixed, 3h-bucket-aligned anchor for the geometry ("position") observation
# fixture and its test. Using an absolute time (not `now`) keeps `time_bucket`
# alignment deterministic: `time_bucket('3h', ts)` aligns to a fixed epoch
# origin, so whether two wall-clock-relative points share a 3h bucket depends
# on the hour the test happens to run. Midnight is a 3h boundary, so points at
# +1h/+2h always fall in the single [00:00, 03:00) bucket.
_GEOMETRY_ANCHOR = datetime(2024, 1, 1, 0, 0, 0)


def _write_observation_parquet(
    obs_dir: Path,
    entity_id: str,
    property_name: str,
    rows: list[tuple[datetime, Any]],
    value_sql_type: str = "DOUBLE",
) -> None:
    """Mirrors examples/oil_gas/seed_demo.py's write-side layout:
    <obs_dir>/<escaped entity_id>/<property>.parquet, columns (t, v)."""
    entity_dir = obs_dir / entity_id.replace(":", "_")
    entity_dir.mkdir(parents=True, exist_ok=True)
    path = entity_dir / f"{property_name}.parquet"
    con = duckdb.connect()
    con.execute(f"CREATE TABLE obs (t TIMESTAMP, v {value_sql_type})")
    if rows:
        con.executemany("INSERT INTO obs VALUES (?, ?)", rows)
    con.execute(f"COPY obs TO {str(path)!r} (FORMAT PARQUET)")
    con.close()


@pytest.fixture
def project_dir(tmp_path: Path) -> Path:
    project = Project.model_validate(
        {
            "type": "Project",
            "name": "p",
            "version": "0.1.0",
            "connections": {
                "db": {"type": "sqlite", "path": "test_data.db"},
                "obs": {"type": "parquet_directory", "path": "obs"},
                "docs": {"type": "file", "path": "documents"},
            },
        }
    )
    field_et = EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "Field",
            "extends": "Location",
            "identity": {"name": {"type": "string"}},
            # pose: true — traversal also yields each well's pose in this
            # field's local scene frame (via well_sites.pose_json below).
            "relationships": {"contains": {"target": "Well", "cardinality": "many", "pose": True}},
            "data_source": {
                "connection": "db",
                "table": "fields",
                "id_column": "id",
                "id_prefix": "field:",
                "columns": {"identity.name": "name"},
                "relationships": {
                    "contains": {
                        "via_table": "well_sites",
                        "via_from_column": "field_id",
                        "via_to_column": "well_id",
                        "via_from_prefix": "field:",
                        "via_to_prefix": "well:",
                        "pose_column": "pose_json",
                    }
                },
            },
        }
    )
    basin_et = EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "Basin",
            "extends": "Location",
            "identity": {"name": {"type": "string"}},
            # deliberately no data_source: schema-only, per gap #1
        }
    )
    well_et = EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "Well",
            "extends": "PhysicalAsset",
            "identity": {"name": {"type": "string"}},
            "documents": {
                "manual": {
                    "media_type": "application/pdf",
                    "data_source": {
                        "connection": "docs",
                        "path_template": "manuals/{entity_id}.pdf",
                    },
                },
                # constant template — one shared model for every instance
                "asset_model": {
                    "media_type": "model/gltf-binary",
                    "data_source": {"connection": "docs", "path_template": "models/well.glb"},
                },
                "log_suite": {"media_type": "application/x-las"},  # declared, unbound
            },
            "state": {
                "status": {"value_type": "string"},
                # Form A (water_cut, file-shaped) + Form B (well_events,
                # simple-FK inverse) combined, mirroring the real
                # Well.health_index worked trace.
                "health_index": {
                    "value_type": "float",
                    "derived_from": {
                        "inputs": {
                            "avg_water_cut": {
                                "observation": "water_cut",
                                "window": "30d",
                                "agg": "avg",
                                "default": 0,
                            },
                            "fault_count": {
                                "from": "well_events",
                                "filter": "identity.event_type = 'fault'",
                                "window": "90d",
                                "agg": "count",
                                "default": 0,
                            },
                        },
                        "expr": "avg_water_cut + fault_count",
                    },
                },
                # Form B only, via a via_table-bound inverse — exercises
                # the NotImplementedError branch.
                "inspection_count": {
                    "value_type": "float",
                    "derived_from": {
                        "inputs": {
                            "insp": {
                                "from": "well_inspections",
                                "filter": "identity.occurred_at IS NOT NULL",
                                "window": "90d",
                                "agg": "count",
                                "default": 0,
                            }
                        },
                        "expr": "insp",
                    },
                },
            },
            "observations": {
                # File-shaped: parquet_directory connection, per-entity file.
                "water_cut": {
                    "value_type": "float",
                    "data_source": {
                        "connection": "obs",
                        "path_template": "{entity_id}/{property}.parquet",
                        "timestamp_column": "t",
                        "value_column": "v",
                    },
                },
                # Table-shaped: a plain sqlite table, filtered by entity_id_column.
                "tubing_pressure": {
                    "value_type": "float",
                    "data_source": {
                        "connection": "db",
                        "table": "well_observations",
                        "entity_id_column": "well_id",
                        "timestamp_column": "t",
                        "value_column": "v",
                    },
                },
                # Geometry-valued: a continuous position stream (file-shaped).
                "position": {
                    "value_type": "geometry",
                    "data_source": {
                        "connection": "obs",
                        "path_template": "{entity_id}/{property}.parquet",
                        "timestamp_column": "t",
                        "value_column": "v",
                    },
                },
                # Exists but empty — for get_latest_observation's EntityNotFound case.
                "dry_gas_rate": {
                    "value_type": "float",
                    "data_source": {
                        "connection": "obs",
                        "path_template": "{entity_id}/{property}.parquet",
                        "timestamp_column": "t",
                        "value_column": "v",
                    },
                },
                # Tag-shaped: needs a tag connector.
                "flow_rate": {
                    "value_type": "float",
                    "data_source": {"connection": "db", "tag_template": "PLANT.{entity_id}.FLOW"},
                },
                # No data_source at all — hand-authored-only, FieldNotSupported.
                "notes": {"value_type": "string"},
            },
            "relationships": {
                "field": {"target": "Field"},
                "basin": {"target": "Basin"},
            },
            "data_source": {
                "connection": "db",
                "table": "wells",
                "id_column": "id",
                "id_prefix": "well:",
                "valid_from_column": "valid_from",
                "valid_to_column": "valid_to",
                "columns": {"identity.name": "name", "state.status": "status"},
                "relationships": {"field": {"column": "field_id", "id_prefix": "field:"}},
            },
        }
    )
    well_event_et = EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "WellEvent",
            "extends": "Event",
            "identity": {
                "occurred_at": {"type": "datetime", "required": True},
                "event_type": {"type": "string"},
            },
            "relationships": {
                "subject": {"target": "Well", "cardinality": "one", "inverse": "well_events"}
            },
            "data_source": {
                "connection": "db",
                "table": "well_events",
                "id_column": "id",
                "id_prefix": "event:",
                "columns": {
                    "identity.occurred_at": "occurred_at",
                    "identity.event_type": "event_type",
                },
                "relationships": {"subject": {"column": "well_id", "id_prefix": "well:"}},
            },
        }
    )
    inspection_et = EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "Inspection",
            "extends": "Event",
            "identity": {"occurred_at": {"type": "datetime", "required": True}},
            "relationships": {
                "subject": {"target": "Well", "cardinality": "one", "inverse": "well_inspections"}
            },
            "data_source": {
                "connection": "db",
                "table": "inspections",
                "id_column": "id",
                "id_prefix": "inspection:",
                "columns": {"identity.occurred_at": "occurred_at"},
                "relationships": {
                    "subject": {
                        "via_table": "well_inspection_links",
                        "via_from_column": "inspection_id",
                        "via_to_column": "well_id",
                        "via_from_prefix": "inspection:",
                        "via_to_prefix": "well:",
                    }
                },
            },
        }
    )

    db_path = tmp_path / "test_data.db"
    con = sqlite3.connect(str(db_path))
    con.execute("CREATE TABLE fields (id INTEGER, name TEXT)")
    con.execute("INSERT INTO fields VALUES (1, 'Arlen')")
    con.execute(
        "CREATE TABLE wells (id INTEGER, name TEXT, status TEXT, field_id INTEGER, "
        "valid_from TIMESTAMP, valid_to TIMESTAMP)"
    )
    con.execute("INSERT INTO wells VALUES (1, 'Well A', 'active', 1, '2020-01-01', '2021-01-01')")
    con.execute("INSERT INTO wells VALUES (1, 'Well A', 'shut-in', 1, '2021-01-01', NULL)")
    con.execute("INSERT INTO wells VALUES (2, 'Well B', 'active', NULL, '2020-01-01', NULL)")

    con.execute("CREATE TABLE well_observations (well_id INTEGER, t TIMESTAMP, v DOUBLE)")
    now = datetime.now()
    con.execute(
        "INSERT INTO well_observations VALUES (?, ?, ?)",
        (1, (now - timedelta(days=1)).isoformat(), 55.0),
    )

    con.execute(
        "CREATE TABLE well_events (id INTEGER, event_type TEXT, occurred_at TIMESTAMP, "
        "well_id INTEGER)"
    )
    con.executemany(
        "INSERT INTO well_events VALUES (?, ?, ?, ?)",
        [
            (1, "fault", (now - timedelta(days=10)).isoformat(), 1),
            (2, "fault", (now - timedelta(days=20)).isoformat(), 1),
            (3, "fault", (now - timedelta(days=120)).isoformat(), 1),  # outside 90d window
            (4, "inspection", (now - timedelta(days=10)).isoformat(), 1),  # wrong event_type
            (5, "fault", (now - timedelta(days=10)).isoformat(), 2),  # wrong well
        ],
    )

    con.execute("CREATE TABLE well_sites (field_id INTEGER, well_id INTEGER, pose_json TEXT)")
    con.executemany(
        "INSERT INTO well_sites VALUES (?, ?, ?)",
        [
            (1, 1, '{"position": [10.0, 0.0, 5.0], "rotation": [0, 90, 0]}'),
            (1, 2, None),  # a member with no pose recorded degrades to pose=None
        ],
    )

    con.execute("CREATE TABLE inspections (id INTEGER, occurred_at TIMESTAMP)")
    con.execute("CREATE TABLE well_inspection_links (well_id INTEGER, inspection_id INTEGER)")

    con.commit()
    con.close()

    docs_dir = tmp_path / "documents"
    (docs_dir / "manuals").mkdir(parents=True)
    (docs_dir / "manuals" / "well_1.pdf").write_bytes(b"%PDF-manual-for-well-1")
    (docs_dir / "models").mkdir()
    (docs_dir / "models" / "well.glb").write_bytes(b"glTF-shared-model")

    obs_dir = tmp_path / "obs"
    _write_observation_parquet(
        obs_dir,
        "well:1",
        "water_cut",
        [
            (now - timedelta(days=5), 10.0),
            (now - timedelta(days=15), 20.0),
            (now - timedelta(days=25), 30.0),
            (now - timedelta(days=60), 999.0),  # outside 30d window
        ],
    )
    _write_observation_parquet(
        obs_dir,
        "well:1",
        "position",
        [
            (_GEOMETRY_ANCHOR + timedelta(hours=1), "POINT(1 1)"),
            (_GEOMETRY_ANCHOR + timedelta(hours=2), "POINT(2 2)"),
        ],
        value_sql_type="VARCHAR",
    )
    _write_observation_parquet(obs_dir, "well:1", "dry_gas_rate", [])

    compile_project(
        project,
        {
            "Well": well_et,
            "Field": field_et,
            "Basin": basin_et,
            "WellEvent": well_event_et,
            "Inspection": inspection_et,
        },
        store.default_ontology_path(tmp_path),
    )
    return tmp_path


@pytest.fixture
def engine(project_dir: Path):
    with HenosisEngine(project_dir) as eng:
        yield eng


# --- get_entity ---------------------------------------------------------------


def test_get_entity_default_projection(engine: HenosisEngine) -> None:
    e = engine.get_entity("Well", "well:1")
    assert e.type == "Well"
    assert e.id == "well:1"
    assert e.identity == {"name": "Well A"}
    assert e.state == {"status": "shut-in"}  # current row


def test_get_entity_at_point_in_time(engine: HenosisEngine) -> None:
    at = datetime(2020, 6, 1, tzinfo=UTC)
    e = engine.get_entity("Well", "well:1", at=at)
    assert e.state == {"status": "active"}


def test_get_entity_not_found(engine: HenosisEngine) -> None:
    with pytest.raises(EntityNotFound):
        engine.get_entity("Well", "well:999")


def test_get_entity_type_not_found(engine: HenosisEngine) -> None:
    with pytest.raises(TypeNotFound):
        engine.get_entity("NoSuchType", "x:1")


def test_type_not_found_error_lists_valid_options(engine: HenosisEngine) -> None:
    # Errors-as-guidance (P2): a wrong EntityType name self-corrects in one turn
    # because the message carries the valid set, not just the rejection.
    with pytest.raises(TypeNotFound, match="valid EntityTypes:.*Well") as exc:
        engine.get_entity("Wel", "well:1")
    assert "Did you mean 'Well'?" in str(exc.value)


def test_field_not_found_error_lists_valid_fields(engine: HenosisEngine) -> None:
    with pytest.raises(FieldNotFound, match="valid fields:") as exc:
        engine.get_entity("Well", "well:1", fields=["nonexistent_field"])
    assert "Well" in str(exc.value)


def test_get_entity_no_data_source_raises_entity_not_found(engine: HenosisEngine) -> None:
    with pytest.raises(EntityNotFound):
        engine.get_entity("Basin", "basin:1")


def test_get_entity_field_not_supported(engine: HenosisEngine) -> None:
    with pytest.raises(FieldNotSupported):
        engine.get_entity("Well", "well:1", fields=["observations.water_cut"])


def test_get_entity_field_not_found(engine: HenosisEngine) -> None:
    with pytest.raises(FieldNotFound):
        engine.get_entity("Well", "well:1", fields=["identity.nonexistent"])


# --- list_entities / count_entities -------------------------------------------


def test_list_entities_returns_live_rows_only(engine: HenosisEngine) -> None:
    result = engine.list_entities("Well")
    assert result.total == 2
    assert {e.id for e in result.items} == {"well:1", "well:2"}
    assert result.limit == 50
    assert result.offset == 0


def test_list_entities_no_data_source_returns_empty(engine: HenosisEngine) -> None:
    result = engine.list_entities("Basin")
    assert result.items == []
    assert result.total == 0


def test_list_entities_type_not_found(engine: HenosisEngine) -> None:
    with pytest.raises(TypeNotFound):
        engine.list_entities("NoSuchType")


def test_list_entities_with_filter(engine: HenosisEngine) -> None:
    result = engine.list_entities(
        "Well", filters=EntityFilters(properties={"state.status": "active"})
    )
    assert [e.id for e in result.items] == ["well:2"]
    assert result.total == 1


def test_count_entities(engine: HenosisEngine) -> None:
    assert engine.count_entities("Well") == 2


def test_count_entities_no_data_source_returns_zero(engine: HenosisEngine) -> None:
    assert engine.count_entities("Basin") == 0


def test_count_entities_type_not_found(engine: HenosisEngine) -> None:
    with pytest.raises(TypeNotFound):
        engine.count_entities("NoSuchType")


# --- list_types / get_type -----------------------------------------------------


def test_list_types(engine: HenosisEngine) -> None:
    names = {t.name for t in engine.list_types()}
    assert names == {"Well", "Field", "Basin", "WellEvent", "Inspection"}


def test_get_type_well(engine: HenosisEngine) -> None:
    detail = engine.get_type("Well")
    assert detail.has_data_source is True
    assert {p.name for p in detail.identity} == {"name"}
    assert {p.name for p in detail.state} == {"status", "health_index", "inspection_count"}
    assert {p.name for p in detail.observations} == {
        "water_cut",
        "tubing_pressure",
        "position",
        "dry_gas_rate",
        "flow_rate",
        "notes",
    }
    assert {r.name for r in detail.relationships} == {"field", "basin"}


def test_get_type_surfaces_derived_from_provenance(engine: HenosisEngine) -> None:
    """get_type exposes the full `{inputs, expr}` for a derived state
    attribute — not just `derived: True` — so a caller can answer "what is
    this computed from?" from one call (spec 008 surface-gap close)."""
    detail = engine.get_type("Well")
    by_name = {p.name: p for p in detail.state}

    hi = by_name["health_index"]
    assert hi.derived is True
    assert hi.derived_from is not None
    assert hi.derived_from["expr"] == "avg_water_cut + fault_count"
    assert set(hi.derived_from["inputs"]) == {"avg_water_cut", "fault_count"}
    # Form A carries the observation it aggregates; Form B the reverse rel.
    assert hi.derived_from["inputs"]["avg_water_cut"]["observation"] == "water_cut"
    assert hi.derived_from["inputs"]["fault_count"]["from"] == "well_events"

    # A stored/sourced attribute carries no provenance.
    status = by_name["status"]
    assert status.derived is False
    assert status.derived_from is None


def test_get_type_omits_null_derived_from_in_serialised_payload(engine: HenosisEngine) -> None:
    """The MCP/REST payload drops `derived_from` on non-derived properties so
    get_type stays lean — the key appears only where it carries provenance."""
    from henosis.serving.mcp import handlers

    payload = handlers.get_type(engine, "Well")
    by_name = {p["name"]: p for p in payload["state"]}
    assert "derived_from" in by_name["health_index"]
    assert "derived_from" not in by_name["status"]


def test_get_type_basin_has_no_data_source(engine: HenosisEngine) -> None:
    detail = engine.get_type("Basin")
    assert detail.has_data_source is False
    assert {p.name for p in detail.identity} == {"name"}


def test_get_type_not_found(engine: HenosisEngine) -> None:
    with pytest.raises(TypeNotFound):
        engine.get_type("NoSuchType")


# --- get_relationships ----------------------------------------------------------


def test_get_relationships_simple_fk(engine: HenosisEngine) -> None:
    result = engine.get_relationships("well:1", relationship="field")
    assert result.entity_id == "well:1"
    assert len(result.items) == 1
    assert result.items[0].relationship == "field"
    assert result.items[0].target.id == "field:1"
    assert result.items[0].target.identity == {"name": "Arlen"}


def test_get_relationships_null_fk_returns_empty(engine: HenosisEngine) -> None:
    result = engine.get_relationships("well:2", relationship="field")
    assert result.items == []


def test_get_relationships_unknown_relationship_raises_field_not_found(
    engine: HenosisEngine,
) -> None:
    with pytest.raises(FieldNotFound):
        engine.get_relationships("well:1", relationship="nonexistent")


def test_get_relationships_no_binding_raises_field_not_supported(engine: HenosisEngine) -> None:
    with pytest.raises(FieldNotSupported):
        engine.get_relationships("well:1", relationship="basin")


def test_get_document_file_shaped(engine: HenosisEngine) -> None:
    result = engine.get_document("well:1", "manual")
    assert result.media_type == "application/pdf"
    assert result.content == b"%PDF-manual-for-well-1"
    assert result.url is None


def test_get_document_constant_template_shared_file(engine: HenosisEngine) -> None:
    # No {entity_id} placeholder — every instance resolves the same file.
    assert engine.get_document("well:1", "asset_model").content == b"glTF-shared-model"
    assert engine.get_document("well:2", "asset_model").content == b"glTF-shared-model"


def test_get_document_undeclared_raises_field_not_found(engine: HenosisEngine) -> None:
    with pytest.raises(FieldNotFound):
        engine.get_document("well:1", "nonexistent")


def test_get_document_unbound_raises_field_not_supported(engine: HenosisEngine) -> None:
    with pytest.raises(FieldNotSupported):
        engine.get_document("well:1", "log_suite")


def test_get_document_missing_file_raises_document_not_found(engine: HenosisEngine) -> None:
    with pytest.raises(DocumentNotFound):
        engine.get_document("well:2", "manual")  # no manuals/well_2.pdf seeded


def test_get_document_traversal_guarded(engine: HenosisEngine) -> None:
    # A hostile id whose escaped form still contains path separators must
    # not resolve outside the connection's base directory.
    with pytest.raises(ValueError, match="escapes"):
        engine.get_document("well:../../../../../../secrets", "manual")


def test_get_relationships_via_table_pose(engine: HenosisEngine) -> None:
    result = engine.get_relationships("field:1", relationship="contains")
    by_id = {item.target.id: item for item in result.items}
    assert set(by_id) == {"well:1", "well:2"}
    assert by_id["well:1"].pose == {"position": [10.0, 0.0, 5.0], "rotation": [0, 90, 0]}
    assert by_id["well:2"].pose is None


def test_get_type_relationship_pose_flag(engine: HenosisEngine) -> None:
    detail = engine.get_type("Field")
    contains = next(r for r in detail.relationships if r.name == "contains")
    assert contains.pose is True
    field_rel = next(r for r in engine.get_type("Well").relationships if r.name == "field")
    assert field_rel.pose is False


def test_get_relationships_inbound_readonly_empty(engine: HenosisEngine) -> None:
    # Inbound is graph-backed; on an unsynced (read-only) engine it returns
    # empty rather than raising, and reports no watermark.
    result = engine.get_relationships("well:1", direction="inbound")
    assert result.items == [] and result.synced_at is None


def test_get_relationships_both_outbound_live(engine: HenosisEngine) -> None:
    # both = live outbound + graph inbound; with a bound relationship named and
    # no sync, only the live outbound side yields results.
    result = engine.get_relationships("well:1", relationship="field", direction="both")
    assert {i.target.id for i in result.items} == {"field:1"}
    assert result.synced_at is None


def test_get_relationships_all_relationships_when_none_named(engine: HenosisEngine) -> None:
    with pytest.raises(FieldNotSupported):
        # "basin" has no binding — iterating all declared relationships
        # on Well hits it before/after "field" and should still surface.
        engine.get_relationships("well:1")


def test_get_relationships_target_type_filters(engine: HenosisEngine) -> None:
    result = engine.get_relationships("well:1", relationship="field", target_type="Basin")
    assert result.items == []


def test_get_relationships_type_not_found_for_unknown_prefix(engine: HenosisEngine) -> None:
    with pytest.raises(TypeNotFound):
        engine.get_relationships("nosuch:1")


def test_get_relationships_filters_post_fetch(engine: HenosisEngine) -> None:
    result = engine.get_relationships(
        "well:1",
        relationship="field",
        filters=EntityFilters(properties={"identity.name": "Nonexistent"}),
    )
    assert result.items == []

    result_match = engine.get_relationships(
        "well:1",
        relationship="field",
        filters=EntityFilters(properties={"identity.name": "Arlen"}),
    )
    assert len(result_match.items) == 1


# --- connector error redaction (end-to-end through HenosisEngine) -------------


def test_engine_open_fails_cleanly_on_unattached_connection(tmp_path: Path) -> None:
    project = Project.model_validate(
        {
            "type": "Project",
            "name": "p",
            "version": "0.1.0",
            "connections": {"bq": {"type": "bigquery", "account": "x"}},
        }
    )
    compile_project(project, {}, store.default_ontology_path(tmp_path))
    with pytest.raises(ConnectorError):
        HenosisEngine(tmp_path)


# --- get_observations / get_latest_observation (file- and table-based) --------


def test_get_observations_file_shaped_raw(engine: HenosisEngine) -> None:
    now = datetime.now()
    result = engine.get_observations("well:1", "water_cut", from_=now - timedelta(days=90), to=now)
    assert result.entity_id == "well:1"
    assert result.property == "water_cut"
    assert result.value_type == "float"
    assert sorted(p.value for p in result.points) == [10.0, 20.0, 30.0, 999.0]


def test_get_observations_file_shaped_range_filter(engine: HenosisEngine) -> None:
    now = datetime.now()
    result = engine.get_observations("well:1", "water_cut", from_=now - timedelta(days=30), to=now)
    assert sorted(p.value for p in result.points) == [10.0, 20.0, 30.0]


def test_get_observations_bucketed_aggregation(engine: HenosisEngine) -> None:
    # time_bucket() aligns to a fixed absolute origin, not to from_/to, so
    # a 90d bucket over a 90d range isn't guaranteed to land in one
    # bucket — assert on sum's distributive invariant instead, which
    # holds regardless of how many buckets the range splits into.
    now = datetime.now()
    result = engine.get_observations(
        "well:1",
        "water_cut",
        from_=now - timedelta(days=90),
        to=now,
        resolution="90d",
        aggregation="sum",
    )
    assert sum(p.value for p in result.points) == pytest.approx(10.0 + 20.0 + 30.0 + 999.0)


def test_mix_sums_an_observation_by_group(engine: HenosisEngine) -> None:
    now = datetime.now()
    out = engine.mix(
        "entity.type == 'Well'", "water_cut", "status", now - timedelta(days=30), now, "1d"
    )
    assert out["groups"] and out["points"]
    total = sum(v for p in out["points"] for v in p["values"].values())
    assert total == pytest.approx(10.0 + 20.0 + 30.0)


def test_mix_split_puts_negatives_in_their_own_group(engine: HenosisEngine) -> None:
    now = datetime.now()
    plain = engine.mix(
        "entity.type == 'Well'", "water_cut", "status", now - timedelta(days=30), now, "1d"
    )
    split = engine.mix(
        "entity.type == 'Well'",
        "water_cut",
        "status",
        now - timedelta(days=30),
        now,
        "1d",
        split=plain["groups"],
    )
    assert not any(
        g.endswith("__negative") for g in split["groups"]
    )  # no negative readings in the fixture
    assert split["groups"] == plain["groups"]


def test_get_observations_table_shaped(engine: HenosisEngine) -> None:
    now = datetime.now()
    result = engine.get_observations(
        "well:1", "tubing_pressure", from_=now - timedelta(days=5), to=now
    )
    assert len(result.points) == 1
    assert result.points[0].value == 55.0


def test_get_observations_geometry_last_aggregation(engine: HenosisEngine) -> None:
    result = engine.get_observations(
        "well:1",
        "position",
        from_=_GEOMETRY_ANCHOR,
        to=_GEOMETRY_ANCHOR + timedelta(hours=3),
        resolution="3h",
        aggregation="last",
    )
    assert result.value_type == "geometry"
    assert result.crs == "EPSG:4326"
    # Both points (+1h, +2h) fall in the single [00:00, 03:00) bucket, so
    # "last" collapses them to the most recent one.
    assert len(result.points) == 1
    assert result.points[0].value == "POINT(2 2)"


def test_get_observations_geometry_rejects_non_last_aggregation(engine: HenosisEngine) -> None:
    with pytest.raises(ValueError):
        engine.get_observations(
            "well:1",
            "position",
            from_=_GEOMETRY_ANCHOR,
            to=_GEOMETRY_ANCHOR + timedelta(hours=3),
            resolution="3h",
            aggregation="mean",
        )


def test_get_observations_unknown_property_raises_field_not_found(engine: HenosisEngine) -> None:
    now = datetime.now()
    with pytest.raises(FieldNotFound):
        engine.get_observations("well:1", "nonexistent", from_=now - timedelta(days=1), to=now)


def test_get_observations_no_data_source_raises_field_not_supported(engine: HenosisEngine) -> None:
    now = datetime.now()
    with pytest.raises(FieldNotSupported):
        engine.get_observations("well:1", "notes", from_=now - timedelta(days=1), to=now)


def test_get_observations_tag_on_non_tag_connection_raises(engine: HenosisEngine) -> None:
    # flow_rate is tag_template-bound to the sqlite "db" connection — not a
    # historian. Tag observations are supported now (a real tag source fetches
    # and registers a view), so this misconfiguration surfaces as a
    # ConnectorError rather than the old blanket NotImplementedError.
    now = datetime.now()
    with pytest.raises(ConnectorError):
        engine.get_observations("well:1", "flow_rate", from_=now - timedelta(days=1), to=now)


def test_get_observations_unknown_type_raises_type_not_found(engine: HenosisEngine) -> None:
    now = datetime.now()
    with pytest.raises(TypeNotFound):
        engine.get_observations("nosuch:1", "water_cut", from_=now - timedelta(days=1), to=now)


def test_get_latest_observation_file_shaped(engine: HenosisEngine) -> None:
    obs = engine.get_latest_observation("well:1", "water_cut")
    assert obs.value == 10.0  # most recent = 5 days ago


def test_get_latest_observation_table_shaped(engine: HenosisEngine) -> None:
    obs = engine.get_latest_observation("well:1", "tubing_pressure")
    assert obs.value == 55.0


def test_get_latest_observation_no_data_raises_entity_not_found(engine: HenosisEngine) -> None:
    with pytest.raises(EntityNotFound):
        engine.get_latest_observation("well:1", "dry_gas_rate")


# --- derived_from (get_entity only) --------------------------------------------


def test_get_entity_derived_from_form_a_and_b(engine: HenosisEngine) -> None:
    e = engine.get_entity("Well", "well:1", fields=["state.health_index"])
    # avg_water_cut = avg(10, 20, 30) within 30d = 20.0; fault_count = 2
    # (events 1, 2: fault, well:1, within 90d) — events 3/4/5 excluded by
    # window/event_type/well respectively.
    assert e.state["health_index"] == pytest.approx(22.0)


def test_get_entity_derived_form_a_missing_file_uses_default(engine: HenosisEngine) -> None:
    # well:2 has no water_cut parquet: avg_water_cut falls back to 0; fault_count = 1.
    e = engine.get_entity("Well", "well:2", fields=["state.health_index"])
    assert e.state["health_index"] == pytest.approx(1.0)


def test_get_entities_evaluates_derived_state_in_one_batch(engine: HenosisEngine) -> None:
    got = engine.get_entities("Well", ["well:1", "well:2"], fields=["state.health_index"])
    assert got["well:1"].state["health_index"] == pytest.approx(22.0)
    assert got["well:2"].state["health_index"] == pytest.approx(1.0)


def test_select_ranks_by_derived_state(engine: HenosisEngine) -> None:
    rows = engine.select(
        "entity.type == 'Well'",
        project={"h": "derived(entity, 'health_index')"},
        order_by="h",
        descending=True,
    )
    by_id = {e.id: e.computed["h"] for e in rows.items}
    assert by_id["well:1"] == pytest.approx(22.0)
    assert by_id["well:2"] == pytest.approx(1.0)
    assert [e.id for e in rows.items][:2] == ["well:1", "well:2"]


def test_get_entity_derived_from_via_table_not_implemented(engine: HenosisEngine) -> None:
    with pytest.raises(NotImplementedError):
        engine.get_entity("Well", "well:1", fields=["state.inspection_count"])


def test_get_entity_default_projection_excludes_derived_state(engine: HenosisEngine) -> None:
    e = engine.get_entity("Well", "well:1")
    assert "health_index" not in e.state


def test_get_entity_wildcard_excludes_derived_state(engine: HenosisEngine) -> None:
    e = engine.get_entity("Well", "well:1", fields=["*"])
    assert "status" in e.state
    assert "health_index" not in e.state


# --- get_entity_history (calendar-aligned snapshots, SCD2-versioned only) -----


def test_get_entity_history_yearly_snapshots(engine: HenosisEngine) -> None:
    result = engine.get_entity_history(
        "Well", "well:1", grain="yearly", from_=datetime(2020, 1, 1), to=datetime(2022, 1, 1)
    )
    assert result.entity_id == "well:1"
    assert result.grain == "yearly"
    by_year = {s.at.year: s.state.get("status") for s in result.snapshots}
    assert by_year == {2020: "active", 2021: "shut-in", 2022: "shut-in"}


def test_get_entity_history_temporal_error_on_unversioned_binding(engine: HenosisEngine) -> None:
    with pytest.raises(TemporalError):
        engine.get_entity_history(
            "Field", "field:1", grain="yearly", from_=datetime(2020, 1, 1), to=datetime(2021, 1, 1)
        )


def test_get_entity_history_field_not_supported_for_derived_state(engine: HenosisEngine) -> None:
    with pytest.raises(FieldNotSupported):
        engine.get_entity_history(
            "Well",
            "well:1",
            grain="yearly",
            from_=datetime(2020, 1, 1),
            to=datetime(2021, 1, 1),
            fields=["state.health_index"],
        )


def test_get_entity_history_bad_grain_raises_value_error(engine: HenosisEngine) -> None:
    with pytest.raises(ValueError):
        engine.get_entity_history(
            "Well",
            "well:1",
            grain="weekly",
            from_=datetime(2020, 1, 1),
            to=datetime(2021, 1, 1),
        )


# --- list_connections / test_connection ---------------------------------------


def test_list_connections(engine: HenosisEngine) -> None:
    connections = {c.name: c.connection_type for c in engine.list_connections()}
    assert connections == {"db": "sqlite", "obs": "parquet_directory", "docs": "file"}


def test_test_connection_ok(engine: HenosisEngine) -> None:
    result = engine.test_connection("db")
    assert result.ok is True
    assert result.connection_type == "sqlite"


def test_test_connection_reports_newest_reading_per_observation(engine: HenosisEngine) -> None:
    now = datetime.now()
    pts = engine.get_observations(
        "well:1", "water_cut", from_=now - timedelta(days=90), to=now
    ).points
    newest = max(p.at for p in pts)
    obs = engine.test_connection("obs")
    assert obs.readings is not None
    assert datetime.fromisoformat(obs.readings["water_cut"]).replace(tzinfo=None) == newest.replace(
        microsecond=0
    )
    assert obs.data_until == max(obs.readings.values())
    assert "tubing_pressure" in (engine.test_connection("db").readings or {})


# --- search_entities (free-text name/label lookup) ----------------------------


def test_search_entities_by_name(engine: HenosisEngine) -> None:
    result = engine.search_entities("Well A", types=["Well"])
    assert {i.id for i in result.items} == {"well:1"}
    assert result.items[0].identity["name"] == "Well A"


def test_search_entities_is_case_insensitive_across_types(engine: HenosisEngine) -> None:
    # lowercase query matches Field 'Arlen' (name), no type filter.
    result = engine.search_entities("arlen")
    assert "field:1" in {i.id for i in result.items}


def test_search_entities_type_filter(engine: HenosisEngine) -> None:
    result = engine.search_entities("Well", types=["Well"])
    assert {i.id for i in result.items} == {"well:1", "well:2"}


def test_search_entities_no_match_is_empty(engine: HenosisEngine) -> None:
    result = engine.search_entities("zzz-no-such-entity")
    assert result.items == [] and result.total == 0


def test_search_entities_respects_limit(engine: HenosisEngine) -> None:
    result = engine.search_entities("Well", types=["Well"], limit=1)
    assert len(result.items) == 1


def test_search_entities_unknown_type_raises(engine: HenosisEngine) -> None:
    with pytest.raises(TypeNotFound):
        engine.search_entities("x", types=["NoSuchType"])


# --- filters: IN / multi-value + facet values ---------------------------------


def test_list_entities_in_filter_bare_list(engine: HenosisEngine) -> None:
    # A bare list is IN membership: both statuses match both wells.
    result = engine.list_entities(
        "Well", filters=EntityFilters(properties={"state.status": ["active", "shut-in"]})
    )
    assert {i.id for i in result.items} == {"well:1", "well:2"}


def test_list_entities_in_filter_explicit(engine: HenosisEngine) -> None:
    result = engine.list_entities(
        "Well", filters=EntityFilters(properties={"state.status": {"in": ["active"]}})
    )
    # well:2 is 'active'; well:1 current row is 'shut-in'.
    assert {i.id for i in result.items} == {"well:2"}


def test_list_entities_empty_in_matches_nothing(engine: HenosisEngine) -> None:
    result = engine.list_entities("Well", filters=EntityFilters(properties={"state.status": []}))
    assert result.items == [] and result.total == 0


def test_get_facet_values(engine: HenosisEngine) -> None:
    result = engine.get_facet_values("Well", "state.status")
    assert result.type == "Well" and result.field == "state.status"
    values = {v.value: v.count for v in result.values}
    # current rows: well:1 shut-in, well:2 active.
    assert values == {"shut-in": 1, "active": 1}


def test_get_facet_values_unknown_field_raises(engine: HenosisEngine) -> None:
    with pytest.raises(FieldNotFound):
        engine.get_facet_values("Well", "state.nonexistent")


# --- select (CEL selection language — SELECTION_LANGUAGE.md) -------------------


def test_select_attribute(engine: HenosisEngine) -> None:
    r = engine.select("entity.type == 'Well' && entity.state.status == 'active'")
    assert {i.id for i in r.items} == {"well:2"}  # well:1 current row is shut-in


def test_resolve_ref_accepts_ids_names_and_leading_zeros(engine: HenosisEngine) -> None:
    from henosis.engine.types import EntityNotFound

    assert engine.resolve_ref("well:2") == "well:2"
    assert engine.resolve_ref("Well A") == "well:1"
    assert engine.resolve_ref("well a") == "well:1"
    with pytest.raises(EntityNotFound, match="did you mean"):
        engine.resolve_ref("Well Z")


def test_select_accepts_bare_fields_and_relationship_shorthand(
    engine: HenosisEngine,
) -> None:
    bare = engine.select("entity.type == 'Well' && entity.status == 'active'")
    assert {i.id for i in bare.items} == {"well:2"}
    rel = engine.select("entity.type == 'Well' && 'field:1' in entity.field")
    assert {i.id for i in rel.items} == {"well:1"}


def test_name_in_location_function_does_not_rewrite_other_literals(
    engine: HenosisEngine,
) -> None:
    from henosis.engine.selection import normalise_expression

    out = normalise_expression(engine, "near(entity,'Well A',1) && entity.name != 'Well A'")
    assert out == "near(entity,'well:1',1) && entity.identity.name != 'Well A'"


def test_field_names_match_case_insensitively(engine: HenosisEngine) -> None:
    from henosis.engine.selection import normalise_expression

    assert (
        normalise_expression(engine, "entity.NAME == 'Well A'")
        == "entity.identity.name == 'Well A'"
    )
    assert (
        normalise_expression(engine, "entity.state.Status == 'x'") == "entity.state.status == 'x'"
    )
    assert (
        normalise_expression(engine, "'field:1' in entity.Field")
        == "'field:1' in related(entity,'field')"
    )
    bare = engine.select("entity.type == 'Well' && entity.STATUS == 'active'")
    assert {i.id for i in bare.items} == {"well:2"}


def test_relationship_compared_to_a_name_becomes_membership(engine: HenosisEngine) -> None:
    from henosis.engine.selection import normalise_expression

    assert (
        normalise_expression(engine, "related(entity,'field').name == 'Arlen'")
        == "('field:1' in related(entity,'field'))"
    )
    r = engine.select("entity.type == 'Well' && entity.field == 'Arlen'")
    assert {i.id for i in r.items} == {"well:1"}
    r = engine.select("entity.type == 'Well' && entity.field != 'Arlen'")
    assert {i.id for i in r.items} == {"well:2"}


def test_latest_is_null_without_data_so_no_guard_is_needed(
    engine: HenosisEngine,
) -> None:
    r = engine.select("entity.type == 'Well'", project={"tp": "latest(entity,'tubing_pressure')"})
    assert {i.id: (i.computed or {}).get("tp") for i in r.items} == {
        "well:1": 55.0,
        "well:2": None,
    }


def test_select_in_filter(engine: HenosisEngine) -> None:
    r = engine.select("entity.state.status in ['active','shut-in']", types=["Well"])
    assert {i.id for i in r.items} == {"well:1", "well:2"}


def test_aggregate_count_per_group(engine: HenosisEngine) -> None:
    # Bounded group-by (P6): count wells per status without fetching each.
    groups = engine.aggregate("entity.type == 'Well'", group_by="entity.state.status")
    assert {g.key: g.count for g in groups} == {"active": 1, "shut-in": 1}
    assert all(g.value is None for g in groups)  # plain count has no metric value


def test_aggregate_group_by_relationship(engine: HenosisEngine) -> None:
    # related() yields a list; each target is its own group, not an unhashable key.
    groups = engine.aggregate("entity.type == 'Well'", group_by="related(entity,'field')")
    assert sum(g.count for g in groups) >= 1
    assert all(isinstance(g.key, str) and g.key.startswith("field:") for g in groups)


def test_aggregate_metric_and_missing_metric_guard(engine: HenosisEngine) -> None:
    from henosis.engine.types import SelectionError

    groups = engine.aggregate(
        "entity.type == 'Well' && has_obs(entity,'tubing_pressure')",
        group_by="entity.state.status",
        metric="latest(entity,'tubing_pressure')",
        aggregate="avg",
    )
    # Only well:1 (shut-in) has tubing_pressure data.
    assert {g.key: g.value for g in groups} == {"shut-in": 55.0}
    with pytest.raises(SelectionError, match="needs a `metric`"):
        engine.aggregate("entity.type == 'Well'", group_by="entity.state.status", aggregate="avg")


def test_select_warning_view_observation_threshold(engine: HenosisEngine) -> None:
    # well:1 has a tubing_pressure reading (55.0); well:2 has none → guard excludes it.
    r = engine.select(
        "entity.type == 'Well' && has_obs(entity,'tubing_pressure') "
        "&& latest(entity,'tubing_pressure') < 100.0"
    )
    assert {i.id for i in r.items} == {"well:1"}


def test_select_observation_window_aggregate(engine: HenosisEngine) -> None:
    r = engine.select(
        "entity.type == 'Well' && has_obs(entity,'tubing_pressure') "
        "&& avg(entity,'tubing_pressure','7d') > 50.0"
    )
    assert {i.id for i in r.items} == {"well:1"}


def test_select_no_obs_data_excluded_by_guard(engine: HenosisEngine) -> None:
    # `notes` is declared but has no data_source → has_obs is false everywhere.
    r = engine.select("entity.type == 'Well' && has_obs(entity,'notes')")
    assert r.items == []


def test_select_search_function(engine: HenosisEngine) -> None:
    r = engine.select("search(entity, 'well a')", types=["Well"])
    assert {i.id for i in r.items} == {"well:1"}


def test_select_cross_type_skips_types_missing_the_field(engine: HenosisEngine) -> None:
    # No type anchor: Well has state.status; Field/Basin/etc. don't → those
    # entities are gracefully skipped rather than erroring the whole selection.
    r = engine.select("entity.state.status == 'active'")
    assert {i.id for i in r.items} == {"well:2"}


def test_select_related_relationship(engine: HenosisEngine) -> None:
    # well:1 declares field_id -> field:1; well:2 has none. `related` resolves
    # outbound relationship targets so we can filter by them.
    r = engine.select("entity.type == 'Well' && ('field:1' in related(entity,'field'))")
    assert {i.id for i in r.items} == {"well:1"}


def test_select_related_inbound_projection(writable_engine: HenosisEngine) -> None:
    # well:1 --field--> field:1 (outbound). Counting the wells that point AT a
    # field needs direction='inbound' — an outbound related() can't reach them.
    # Inbound is graph-backed, so sync first.
    writable_engine.sync()
    r = writable_engine.select(
        "entity.type == 'Field'",
        types=["Field"],
        project={"wells": "size(related(entity,'field','inbound'))"},
    )
    by_id = {i.id: i.computed for i in r.items}
    assert by_id["field:1"] == {"wells": 1}  # only well:1 links field:1


def test_select_invalid_expression_raises(engine: HenosisEngine) -> None:
    from henosis.engine.types import SelectionError

    with pytest.raises(SelectionError):
        engine.select("this is not (((valid cel")


def test_select_projection_populates_computed(engine: HenosisEngine) -> None:
    # A projected column lands on each stub's `.computed`, computed with the
    # same functions the filter uses.
    r = engine.select(
        "entity.type == 'Well' && has_obs(entity,'tubing_pressure')",
        project={"p": "latest(entity,'tubing_pressure')"},
    )
    assert len(r.items) == 1
    assert r.items[0].id == "well:1"
    assert r.items[0].computed == {"p": 55.0}


def test_select_order_by_ranks_unranked_last(engine: HenosisEngine) -> None:
    # No has_obs guard: well:2 has no tubing_pressure, so its projected value is
    # None (kept, not dropped) and it ranks LAST despite descending order.
    r = engine.select(
        "entity.type == 'Well'",
        project={"p": "latest(entity,'tubing_pressure')"},
        order_by="p",
        descending=True,
    )
    assert [i.id for i in r.items] == ["well:1", "well:2"]
    assert r.items[0].computed["p"] == 55.0
    assert r.items[1].computed["p"] is None


def test_select_order_by_related_count_topn(engine: HenosisEngine) -> None:
    # Rank by a projected relationship count and keep the top 1 — truncation
    # happens AFTER the full set is ranked (well:1 has field:1; well:2 none).
    r = engine.select(
        "entity.type == 'Well'",
        project={"nf": "size(related(entity,'field'))"},
        order_by="nf",
        descending=True,
        limit=1,
    )
    assert [i.id for i in r.items] == ["well:1"]
    assert r.items[0].computed["nf"] == 1


def test_select_order_by_is_own_expression(engine: HenosisEngine) -> None:
    # order_by that isn't a projection key is evaluated as its own CEL scalar.
    # Ascending: well:2 (0 fields) before well:1 (1 field).
    r = engine.select(
        "entity.type == 'Well'",
        order_by="size(related(entity,'field'))",
    )
    assert [i.id for i in r.items] == ["well:2", "well:1"]


def test_select_without_projection_leaves_computed_none(engine: HenosisEngine) -> None:
    r = engine.select("entity.type == 'Well' && entity.state.status == 'active'")
    assert r.items[0].computed is None


def test_select_attribute_pushdown(engine: HenosisEngine) -> None:
    # A pure string-equality filter pushes down to list_entities (source-side),
    # so it is not bounded by an artificial candidate cap.
    from henosis.engine import selection

    pushdown = selection._extract_pushdown_filters(
        "entity.type == 'Well' && entity.state.status == 'active'"
    )
    assert pushdown is not None and pushdown.properties == {"state.status": "active"}
    # `||` and negation disable push-down (correctness over optimisation).
    assert selection._extract_pushdown_filters("entity.state.status == 'a' || x") is None
    assert selection._extract_pushdown_filters("!(entity.state.status == 'a')") is None


# --- graph sync -----------------------------------------------------------------


@pytest.fixture
def writable_engine(project_dir: Path):
    # sync writes the graph tables, so the ontology is attached writable
    # (serving stays read-only).
    with HenosisEngine(project_dir, read_only=False) as eng:
        yield eng


def test_sync_populates_fk_edges(writable_engine: HenosisEngine) -> None:
    report = writable_engine.sync()
    con = writable_engine._session.con
    # well:1 declares field_id → field: (test_get_relationships_simple_fk).
    edge = con.execute(
        "SELECT to_id FROM graph_edges WHERE from_id = 'well:1' AND relationship = 'field'"
    ).fetchone()
    assert edge is not None and edge[0].startswith("field:")
    # Nodes upserted for the synced types.
    nodes = con.execute("SELECT count(*) FROM graph_nodes WHERE entity_id = 'well:1'")
    assert nodes.fetchone()[0] == 1
    assert report.edges > 0 and report.nodes > 0
    assert not report.failed


def test_sync_null_fk_produces_no_edge(writable_engine: HenosisEngine) -> None:
    writable_engine.sync()
    con = writable_engine._session.con
    # well:2 has a NULL field_id (test_get_relationships_null_fk_returns_empty).
    assert (
        con.execute(
            "SELECT count(*) FROM graph_edges WHERE from_id = 'well:2' AND relationship = 'field'"
        ).fetchone()[0]
        == 0
    )


def test_sync_is_idempotent_full_refresh(writable_engine: HenosisEngine) -> None:
    r1 = writable_engine.sync()
    r2 = writable_engine.sync()
    # Full refresh: a second sync yields the same edge set, not duplicates.
    assert r1.edges == r2.edges
    con = writable_engine._session.con
    dupes = con.execute(
        "SELECT count(*) FROM ("
        "  SELECT from_id, relationship, to_id FROM graph_edges "
        "  GROUP BY from_id, relationship, to_id HAVING count(*) > 1)"
    ).fetchone()[0]
    assert dupes == 0


def test_graph_report_after_sync(writable_engine: HenosisEngine) -> None:
    writable_engine.sync()
    rep = writable_engine.graph_report()
    assert rep["nodes"] > 0
    assert rep["edges"] > 0
    assert "field" in rep["edges_by_relationship"]


# --- traverse (bounded network trace — 004 T015) ------------------------------


def test_traverse_single_hop_contains(writable_engine: HenosisEngine) -> None:
    writable_engine.sync()
    trace = writable_engine.traverse("field:1", "contains", max_depth=3)
    ids = {n.id: n.depth for n in trace.nodes}
    assert ids["field:1"] == 0  # origin
    assert ids["well:1"] == 1 and ids["well:2"] == 1  # field:1 contains both
    assert {(e.from_id, e.to_id) for e in trace.edges} == {
        ("field:1", "well:1"),
        ("field:1", "well:2"),
    }
    assert trace.truncated is None  # wells have no further `contains` edges
    assert trace.last_synced_at is not None  # watermark stamped by sync


def test_traverse_is_cycle_safe(writable_engine: HenosisEngine) -> None:
    writable_engine.sync()
    con = writable_engine._session.con
    # Inject a 2-cycle on the declared `contains` relationship.
    con.execute(
        "INSERT INTO graph_edges (from_id, relationship, to_id, source_id) "
        "VALUES ('well:1', 'contains', 'field:1', 'db') ON CONFLICT DO NOTHING"
    )
    trace = writable_engine.traverse("field:1", "contains", max_depth=5)  # must terminate
    # Each node appears once despite the cycle.
    assert len(trace.nodes) == len({n.id for n in trace.nodes})
    assert {n.id for n in trace.nodes} == {"field:1", "well:1", "well:2"}


def test_traverse_unknown_relationship_raises(writable_engine: HenosisEngine) -> None:
    writable_engine.sync()
    with pytest.raises(FieldNotFound):
        writable_engine.traverse("field:1", "nonexistent")


def test_traverse_depth_cap_raises(writable_engine: HenosisEngine) -> None:
    with pytest.raises(TraversalError):
        writable_engine.traverse("field:1", "contains", max_depth=51)


def test_traverse_inbound_walks_edges_backward(writable_engine: HenosisEngine) -> None:
    # field:1 --contains--> well:1, well:2. Inbound from a well walks back up to
    # the field in ONE call (the "which upstream entity feeds this?" query, e.g.
    # the wells feeding a pipeline). The relationship is declared on Field, not
    # Well, so inbound validates against the synced edge index, not the start
    # entity's type.
    writable_engine.sync()
    trace = writable_engine.traverse("well:1", "contains", direction="inbound", max_depth=3)
    depths = {n.id: n.depth for n in trace.nodes}
    assert depths == {"well:1": 0, "field:1": 1}
    assert {(e.from_id, e.to_id) for e in trace.edges} == {("field:1", "well:1")}


def test_traverse_inbound_unsynced_relationship_raises(writable_engine: HenosisEngine) -> None:
    writable_engine.sync()
    with pytest.raises(FieldNotFound):
        writable_engine.traverse("well:1", "nonexistent", direction="inbound")


def test_traverse_bad_direction_raises(writable_engine: HenosisEngine) -> None:
    with pytest.raises(ValueError):
        writable_engine.traverse("field:1", "contains", direction="sideways")


# --- impact (what-if outage over a flow network) ------------------------------

_FLOW = [
    ("well:1", "n:a"),
    ("n:a", "n:x"),
    ("n:e", "n:x"),  # only route out is via x
    ("n:x", "n:b"),
    ("n:b", "n:sink1"),
    ("well:2", "n:c"),
    ("n:c", "n:b"),  # b also fed another way
    ("n:x", "n:d"),
    ("n:d", "n:sink2"),  # d only fed via x
]


def _flow_engine(engine: HenosisEngine) -> HenosisEngine:
    engine.sync()
    for f, t in _FLOW:
        engine._session.con.execute(
            "INSERT INTO graph_edges (from_id, relationship, to_id, source_id) "
            "VALUES (?, 'flows', ?, 'db')",
            [f, t],
        )
    return engine


def test_impact_cuts_off_and_strands_only_single_path_nodes(writable_engine: HenosisEngine) -> None:
    result = _flow_engine(writable_engine).impact("n:x", "flows")
    sides = {n.id: n.side for n in result.nodes}
    assert sides == {
        "n:x": "origin",
        "n:a": "upstream",
        "n:e": "upstream",
        "well:1": "upstream",
        "n:d": "downstream",
        "n:sink2": "downstream",
    }
    assert result.rerouted == 2  # b and sink1 still fed from well:2


def test_impact_sums_measures_per_type(writable_engine: HenosisEngine) -> None:
    result = _flow_engine(writable_engine).impact("n:x", "flows", measures=["tubing_pressure"])
    wells = next(t for t in result.totals if t.entity_type == "Well")
    assert wells.count == 1
    assert wells.sums == {"tubing_pressure": 55.0}  # well:1 only; well:2 is rerouted


def test_impact_unknown_relationship_or_node_raises(writable_engine: HenosisEngine) -> None:
    engine = _flow_engine(writable_engine)
    with pytest.raises(FieldNotFound):
        engine.impact("n:x", "nonexistent")
    with pytest.raises(EntityNotFound):
        engine.impact("n:nowhere", "flows")


# --- network_graph (un-centred show-all — SELECTION_LANGUAGE.md follow-up) ----


def test_network_graph_all_edges_for_relationship(writable_engine: HenosisEngine) -> None:
    writable_engine.sync()
    g = writable_engine.network_graph(relationship="contains")
    assert g.relationship == "contains"
    # field:1 contains both wells — every edge of the relationship, un-centred.
    assert {(e.from_id, e.to_id) for e in g.edges} == {
        ("field:1", "well:1"),
        ("field:1", "well:2"),
    }
    node_ids = {n.id for n in g.nodes}
    assert {"field:1", "well:1", "well:2"} <= node_ids
    assert g.truncated is None
    assert g.last_synced_at is not None  # watermark stamped by sync


def test_network_graph_restrict_to_ids_is_induced(writable_engine: HenosisEngine) -> None:
    writable_engine.sync()
    # Induced subgraph: an edge survives only when *both* endpoints are kept.
    g = writable_engine.network_graph(relationship="contains", ids=["field:1", "well:1"])
    assert {(e.from_id, e.to_id) for e in g.edges} == {("field:1", "well:1")}
    assert {n.id for n in g.nodes} == {"field:1", "well:1"}  # well:2 dropped


def test_network_graph_all_relationships_unioned(writable_engine: HenosisEngine) -> None:
    writable_engine.sync()
    g = writable_engine.network_graph()  # relationship=None → every relationship
    assert g.relationship is None
    rels = {e.relationship for e in g.edges}
    assert "contains" in rels and "field" in rels  # both directions present


def test_network_graph_type_restriction_includes_isolated(writable_engine: HenosisEngine) -> None:
    writable_engine.sync()
    # All wells as nodes; no well→well edge exists, so the induced edge set is
    # empty but the isolated well nodes are still returned (all-of-type view).
    g = writable_engine.network_graph(type="Well")
    node_ids = {n.id for n in g.nodes}
    assert {"well:1", "well:2"} <= node_ids
    assert all(n.entity_type == "Well" for n in g.nodes)
    assert g.edges == []


def test_network_graph_caps_by_node_count(writable_engine: HenosisEngine) -> None:
    writable_engine.sync()
    g = writable_engine.network_graph(relationship="contains", max_nodes=2)
    assert g.truncated == "count"
    assert len(g.nodes) == 2
    # No edge dangles onto a dropped node.
    kept = {n.id for n in g.nodes}
    assert all(e.from_id in kept and e.to_id in kept for e in g.edges)


def test_network_graph_empty_ids_returns_empty(writable_engine: HenosisEngine) -> None:
    writable_engine.sync()
    g = writable_engine.network_graph(relationship="contains", ids=[])
    assert g.nodes == [] and g.edges == []


def test_network_graph_unknown_relationship_for_type_raises(
    writable_engine: HenosisEngine,
) -> None:
    writable_engine.sync()
    with pytest.raises(FieldNotFound):
        writable_engine.network_graph(relationship="nope", type="Field")


# --- get_relationships inbound (graph-backed, "as of last sync") --------------


def test_get_relationships_inbound(writable_engine: HenosisEngine) -> None:
    writable_engine.sync()
    # well:1 declares field_id → field:1, so field:1's inbound edges include it.
    result = writable_engine.get_relationships("field:1", direction="inbound")
    referrers = {(i.relationship, i.target.id) for i in result.items}
    assert ("field", "well:1") in referrers
    assert ("field", "well:2") not in referrers  # well:2 has a NULL field_id
    assert result.synced_at is not None  # graph-backed → stamped from sync_state


def test_get_relationships_inbound_relationship_filter(writable_engine: HenosisEngine) -> None:
    writable_engine.sync()
    hit = writable_engine.get_relationships("field:1", relationship="field", direction="inbound")
    assert {i.target.id for i in hit.items} == {"well:1"}
    miss = writable_engine.get_relationships("field:1", relationship="nope", direction="inbound")
    assert miss.items == [] and miss.synced_at is None


def test_get_relationships_inbound_target_type_filter(writable_engine: HenosisEngine) -> None:
    writable_engine.sync()
    keep = writable_engine.get_relationships("field:1", direction="inbound", target_type="Well")
    assert {i.target.id for i in keep.items} == {"well:1"}
    drop = writable_engine.get_relationships("field:1", direction="inbound", target_type="Basin")
    assert drop.items == []


def test_get_relationships_both_unions_directions(writable_engine: HenosisEngine) -> None:
    writable_engine.sync()
    result = writable_engine.get_relationships("field:1", direction="both")
    pairs = {(i.relationship, i.target.id) for i in result.items}
    # Outbound: field:1 contains well:1 + well:2 (live). Inbound: well:1 -field-> field:1.
    assert ("contains", "well:1") in pairs
    assert ("contains", "well:2") in pairs
    assert ("field", "well:1") in pairs


def test_get_relationships_inbound_unsynced_is_empty(writable_engine: HenosisEngine) -> None:
    # No sync() call — the graph index is empty, so inbound yields nothing
    # rather than erroring, and reports no watermark.
    result = writable_engine.get_relationships("field:1", direction="inbound")
    assert result.items == [] and result.synced_at is None


def test_get_relationships_invalid_direction_raises(writable_engine: HenosisEngine) -> None:
    with pytest.raises(ValueError, match="outbound"):
        writable_engine.get_relationships("field:1", direction="sideways")


@pytest.mark.parametrize("prop", ["water_cut", "dry_gas_rate", "tubing_pressure"])
def test_get_latest_observations_matches_one_at_a_time(engine: HenosisEngine, prop: str) -> None:
    # File-backed (one combined read), an empty file, and table-backed (the fallback) all
    # agree with get_latest_observation; entities without data are left out.
    ids = ["well:1", "well:2"]
    expected = {}
    for eid in ids:
        try:
            expected[eid] = engine.get_latest_observation(eid, prop)
        except HenosisError:
            pass
    assert engine.get_latest_observations(ids, prop) == expected


def test_select_reads_file_observations_in_one_batch(
    engine: HenosisEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The page is prefetched, so `has_obs` + `latest` never fall back to per-entity reads.
    calls: list[str] = []
    one = engine.get_latest_observation
    monkeypatch.setattr(engine, "get_latest_observation", lambda e, p: calls.append(e) or one(e, p))
    r = engine.select(
        "entity.type == 'Well' && has_obs(entity,'water_cut')",
        project={"w": "latest(entity,'water_cut')"},
    )
    assert [(i.id, i.computed) for i in r.items] == [("well:1", {"w": 10.0})]
    assert calls == []


@pytest.mark.parametrize("prop", ["water_cut", "dry_gas_rate", "tubing_pressure"])
def test_get_window_stats_matches_per_entity_and_reads_once(
    engine: HenosisEngine, prop: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # File-backed, an empty file, and table-backed: one grouped read, same numbers.
    from henosis.engine.engine import _window_stats

    ids = ["well:1", "well:2"]
    start, end = datetime(2000, 1, 1, tzinfo=UTC), datetime(2100, 1, 1, tzinfo=UTC)
    expected = {}
    for eid in ids:
        try:
            points = engine.get_observations(eid, prop, start, end).points
        except HenosisError:
            continue
        if stats := _window_stats(p.value for p in points):
            expected[eid] = stats
    calls: list[str] = []
    monkeypatch.setattr(engine, "get_observations", lambda e, *a, **k: calls.append(e))
    got = engine.get_window_stats(ids, prop, start, end)
    assert calls == []
    assert got.keys() == expected.keys()
    for eid, stats in expected.items():
        assert got[eid] == pytest.approx(stats)


def test_select_window_aggregates_read_in_one_batch(
    engine: HenosisEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(engine, "get_observations", lambda e, *a, **k: calls.append(e))
    r = engine.select(
        "entity.type == 'Well' && count(entity,'water_cut','36500d') > 0",
        project={"w": "max(entity,'water_cut','36500d')"},
    )
    assert [i.id for i in r.items] == ["well:1"] and r.items[0].computed["w"] == 999.0
    assert calls == []


def test_get_related_ids_matches_get_relationships(engine: HenosisEngine) -> None:
    ids = ["well:1", "well:2"]
    for rel in [r.name for r in engine.get_type("Well").relationships]:
        expected = {}
        for eid in ids:
            try:
                items = engine.get_relationships(eid, relationship=rel).items
            except HenosisError:
                continue
            expected[eid] = sorted(i.target.id for i in items)
        got = {k: sorted(v) for k, v in engine.get_related_ids(ids, rel).items()}
        assert {k: v for k, v in got.items() if k in expected} == expected, rel


def test_source_fields_keeps_only_names_never_config() -> None:
    from henosis.engine.engine import _source_fields

    assert _source_fields("well_name") == {"column": "well_name"}
    assert _source_fields(
        {"connection": "scada", "table": "t", "password": "x", "dsn": "postgres://u:p@h/db", "n": 3}
    ) == {"connection": "scada", "table": "t"}
    assert _source_fields(None) == {}


def test_trace_levels_is_linear_on_a_deep_merging_network() -> None:
    # 30 layers of 4 nodes, each linked to every node of the next: 4**30 paths, 120 nodes.
    con = duckdb.connect()
    con.execute("CREATE TABLE graph_edges (from_id VARCHAR, to_id VARCHAR, relationship VARCHAR)")
    con.executemany(
        "INSERT INTO graph_edges VALUES (?, ?, 'feeds')",
        [(f"n{d}_{i}", f"n{d + 1}_{j}") for d in range(30) for i in range(4) for j in range(4)],
    )
    rows = HenosisEngine._trace_levels(con, "feeds", "n0_0", "outbound", 50)
    reached = {t for _, t, _ in rows}
    assert len(reached) == 120 and max(d for *_, d in rows) == 30
    up = HenosisEngine._trace_levels(con, "feeds", "n30_0", "inbound", 50)
    assert {f for f, _, _ in up} >= {"n0_0", "n0_3"}
