"""Integration-level proof that the real pressure-test example — not a
synthetic unit-test fixture — validates end-to-end: structural parsing,
cross-document resolution, and the expr: DuckDB probe against real seeded
sqlite/parquet data.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from henosis.engine.engine import HenosisEngine
from henosis.ontology import store
from henosis.ontology.compiler import compile_project
from henosis.ontology.loader import extract_project_and_entity_types, load_all_documents
from henosis.ontology.validator import validate_documents, validate_project

# Every EntityType the example declares. Spelled out so adding or dropping one
# is a deliberate edit here, not a silently-passing count.
ENTITY_TYPES = {
    "Activity",
    "Basin",
    "CompletedIntervention",
    "Compressor",
    "Crew",
    "Defect",
    "Deferment",
    "Field",
    "Formation",
    "Licence",
    "MaintenanceStrategy",
    "Operator",
    "Pipeline",
    "PlannedIntervention",
    "Plant",
    "Recommendation",
    "Well",
    "WellEvent",
    "WorkOrder",
}

# The demo's anchor well (seed_demo.py remaps well 1327 to this id); it always
# carries the full observation set, unlike the non-producing wells.
ANCHOR_WELL = "well:arlen-12"


def test_halcyon_basin_validates_with_zero_errors(halcyon_basin_dir: Path) -> None:
    result = validate_project(halcyon_basin_dir)
    assert result.ok, [f"{i.path}: {i.message}" for i in result.errors]


def test_halcyon_basin_has_no_warnings_either(halcyon_basin_dir: Path) -> None:
    # halcyon_basin_demo.yaml only uses sqlite + parquet_directory (both
    # tier-1, always-probed) — so a clean run should have zero warnings
    # too, not just zero errors.
    result = validate_project(halcyon_basin_dir)
    assert result.warnings == [], [f"{i.path}: {i.message}" for i in result.warnings]


def test_halcyon_basin_loads_every_entity_type(halcyon_basin_dir: Path) -> None:
    from henosis.ontology.loader import load_all_documents
    from henosis.ontology.models import EntityType

    docs = load_all_documents(halcyon_basin_dir)
    entity_types = {d.document.name for d in docs if isinstance(d.document, EntityType)}
    assert entity_types == ENTITY_TYPES


def _compile(halcyon_basin_dir: Path):
    docs = load_all_documents(halcyon_basin_dir)
    result = validate_documents(docs, project_dir=halcyon_basin_dir)
    assert result.ok, [f"{i.path}: {i.message}" for i in result.errors]
    project, entity_types = extract_project_and_entity_types(docs)
    assert project is not None
    ontology_path = store.default_ontology_path(halcyon_basin_dir)
    return compile_project(project, entity_types, ontology_path), ontology_path


def test_halcyon_basin_compiles_every_entity_type(halcyon_basin_dir: Path) -> None:
    result, _ = _compile(halcyon_basin_dir)
    assert result.n_entity_types == len(ENTITY_TYPES)


def test_halcyon_basin_compiled_health_index_from_key_round_trips(halcyon_basin_dir: Path) -> None:
    """Real-world pressure test for the from_/from alias landmine, against
    the actual Well.state.health_index YAML, not a synthetic case."""
    _, ontology_path = _compile(halcyon_basin_dir)
    con = store.open_store(ontology_path, read_only=True)
    props = store.list_properties(con, "Well")
    health = next(p for p in props if p.name == "health_index")
    assert "from" in health.derived_from["inputs"]["fault_count_90d"]
    con.close()


def test_halcyon_basin_compiled_constraint_ratio_uses_attribute_and_latest(
    halcyon_basin_dir: Path,
) -> None:
    """Pipeline.state.constraint_ratio exercises the Form C attribute input +
    Form A `agg: latest` (spec/henosis_spec.md § Derived state): a live observation
    over a static identity limit, which no earlier grammar could express."""
    _, ontology_path = _compile(halcyon_basin_dir)
    con = store.open_store(ontology_path, read_only=True)
    try:
        props = store.list_properties(con, "Pipeline")
        cr = next(p for p in props if p.name == "constraint_ratio")
        inputs = cr.derived_from["inputs"]
        assert inputs["inlet_now"]["agg"] == "latest"  # Form A latest (no window)
        assert "window" not in inputs["inlet_now"]
        assert inputs["mawp"]["attribute"] == "identity.mawp_kpa"  # Form C attribute
    finally:
        con.close()


def test_halcyon_basin_compiled_resolves_every_relationship(halcyon_basin_dir: Path) -> None:
    _, ontology_path = _compile(halcyon_basin_dir)
    docs = load_all_documents(halcyon_basin_dir)
    _, entity_types = extract_project_and_entity_types(docs)

    con = store.open_store(ontology_path, read_only=True)
    try:
        for name, et in entity_types.items():
            for rel_name in et.relationships:
                binding = store.resolve_relationship(con, name, rel_name)
                assert binding is not None, f"{name}.{rel_name} did not resolve"
    finally:
        con.close()


# --- Phase 5: get_observations / get_latest_observation / derived_from --------
# Against the real seeded parquet data under data/observations/ (120 daily
# points per producing/injecting well, per seed_demo.py's OBSERVATION_DAYS),
# not a synthetic fixture — the same "prove it against the real example"
# standard the rest of this file already applies.


def test_halcyon_basin_get_observations_water_cut_returns_real_seeded_points(
    halcyon_basin_dir: Path,
) -> None:
    _compile(halcyon_basin_dir)
    now = datetime.now()
    with HenosisEngine(halcyon_basin_dir) as engine:
        result = engine.get_observations(
            ANCHOR_WELL, "water_cut", from_=now - timedelta(days=130), to=now
        )
    assert result.entity_id == ANCHOR_WELL
    assert result.property == "water_cut"
    assert len(result.points) == 120
    assert all(isinstance(p.value, float) for p in result.points)


def test_halcyon_basin_get_latest_observation_water_cut(halcyon_basin_dir: Path) -> None:
    _compile(halcyon_basin_dir)
    with HenosisEngine(halcyon_basin_dir) as engine:
        obs = engine.get_latest_observation(ANCHOR_WELL, "water_cut")
    assert isinstance(obs.value, float)


def test_halcyon_basin_health_index_computes_from_real_data(halcyon_basin_dir: Path) -> None:
    """The Phase 4 milestone was answering a question through generated
    tools alone; this is the Phase 5 equivalent for derived_from — the
    real Well.health_index formula (two Form A observation aggregates +
    one Form B reverse-relationship count, per well.yaml) evaluated
    end-to-end against real seeded parquet + sqlite data, not a
    hand-picked expected literal (the seeded series and "now"-relative
    windows make an exact expected value brittle — see IMPLEMENTATION_PLAN.md
    Phase 5's test-strategy note)."""
    _compile(halcyon_basin_dir)
    with HenosisEngine(halcyon_basin_dir) as engine:
        entity = engine.get_entity("Well", ANCHOR_WELL, fields=["state.health_index"])
    value = entity.state["health_index"]
    assert isinstance(value, float)
    assert value == value  # not NaN


def test_halcyon_basin_form_b_matches_full_id_foreign_keys(halcyon_basin_dir: Path) -> None:
    """defects.asset_id holds the full well id (no id_prefix on the binding), so the
    Form B count must match it rather than the prefix-stripped id."""
    import sqlite3
    from datetime import datetime, timedelta

    _compile(halcyon_basin_dir)
    since = (datetime.now() - timedelta(days=365)).isoformat()
    with sqlite3.connect(halcyon_basin_dir / "data" / "entities.db") as con:
        (expected,) = con.execute(
            "SELECT count(*) FROM defects WHERE asset_id = ? AND occurred_at >= ?",
            [ANCHOR_WELL, since],
        ).fetchone()
    with HenosisEngine(halcyon_basin_dir) as engine:
        entity = engine.get_entity("Well", ANCHOR_WELL, fields=["state.defects_12m"])
    assert entity.state["defects_12m"] == expected


# --- Location search: near / within / distance_km in select ------------------


def test_halcyon_basin_select_near_ranks_pipelines_by_distance(halcyon_basin_dir: Path) -> None:
    from henosis.engine.selection import select_entities

    _compile(halcyon_basin_dir)
    with HenosisEngine(halcyon_basin_dir) as engine:
        hits = select_entities(
            engine,
            f"entity.type == 'Pipeline' && near(entity, '{ANCHOR_WELL}', 2)",
            project={"km": f"distance_km(entity, '{ANCHOR_WELL}')"},
            order_by="km",
        )
    kms = [h.computed["km"] for h in hits]
    assert kms and kms == sorted(kms) and kms[-1] <= 2


def test_halcyon_basin_select_within_field_polygon(halcyon_basin_dir: Path) -> None:
    from henosis.engine.selection import select_entities

    _compile(halcyon_basin_dir)
    with HenosisEngine(halcyon_basin_dir) as engine:
        field_id = engine.get_relationships(ANCHOR_WELL, relationship="field").items[0].target.id
        inside = select_entities(engine, f"entity.type == 'Well' && within(entity, '{field_id}')")
        all_wells = select_entities(engine, "entity.type == 'Well'")
    ids = {w.id for w in inside}
    assert ANCHOR_WELL in ids
    assert 0 < len(ids) < len(all_wells)


def test_halcyon_basin_select_near_skips_local_frame_geometry(halcyon_basin_dir: Path) -> None:
    from henosis.engine.selection import select_entities

    _compile(halcyon_basin_dir)
    with HenosisEngine(halcyon_basin_dir) as engine:
        defects = select_entities(
            engine, f"entity.type == 'Defect' && near(entity, '{ANCHOR_WELL}', 10000)"
        )
    assert defects == []


def test_halcyon_basin_select_unknown_reference_fails_once(halcyon_basin_dir: Path) -> None:
    import pytest

    from henosis.engine.selection import select_entities
    from henosis.engine.types import SelectionError

    _compile(halcyon_basin_dir)
    with (
        HenosisEngine(halcyon_basin_dir) as engine,
        pytest.raises(SelectionError, match="can't locate"),
    ):
        select_entities(engine, "entity.type == 'Well' && near(entity, 'well:nope', 5)")


def test_halcyon_basin_sources_ties_model_to_tables(halcyon_basin_dir: Path) -> None:
    _compile(halcyon_basin_dir)
    with HenosisEngine(halcyon_basin_dir) as engine:
        well = engine.get_sources()["types"]["Well"]
    assert well["connection"] and well["table"]
    assert well["fields"]["identity.name"] == {"column": "name"}
    assert "expr" in well["fields"]["identity.total_depth_m"]
    assert well["relationships"]["feeds"]["column"]
    assert all("connection" in o for o in well["observations"].values())
