"""End-to-end proof that HenosisEngine works over a compiled ontology, using
the dedicated self-contained `demo` fixture (fixed sqlite data) rather than the
mutable cooper_basin example — so these assertions stay stable as the example
evolves. See tests/integration/_demo_project.py for the fixture's fixed data.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from _demo_project import MOOMBA_WELL_NAMES, TYPE_NAMES, WELL_TOTAL

from henosis.engine.engine import HenosisEngine
from henosis.engine.types import TypeNotFound


@pytest.fixture
def engine(demo_dir: Path):
    with HenosisEngine(demo_dir) as eng:
        yield eng


def test_get_entity_maps_identity_and_expr_transforms(engine: HenosisEngine) -> None:
    # _demo_project: well:1 = {name: "Moomba 12", uwi: "AU-MB012",
    # total_depth_ft: 8202.1, status_code: PRODN}
    e = engine.get_entity("Well", "well:1")
    assert e.identity["name"] == "Moomba 12"
    assert e.identity["uwi"] == "AU-MB012"
    # total_depth_m expr: total_depth_ft * 0.3048
    assert e.identity["total_depth_m"] == pytest.approx(8202.1 * 0.3048)
    # current_status expr: CASE status_code ... 'PRODN' -> 'production'
    assert e.identity["current_status"] == "production"


def test_list_entities_well_count(engine: HenosisEngine) -> None:
    result = engine.list_entities("Well", limit=100)
    assert result.total == WELL_TOTAL
    assert len(result.items) == WELL_TOTAL


def test_count_entities_matches_list_entities_total(engine: HenosisEngine) -> None:
    assert engine.count_entities("Well") == engine.list_entities("Well").total


def test_list_types_matches_fixture(engine: HenosisEngine) -> None:
    assert {t.name for t in engine.list_types()} == TYPE_NAMES


def test_get_type_well_matches_compiled_ontology(engine: HenosisEngine) -> None:
    detail = engine.get_type("Well")
    assert detail.has_data_source is True

    identity_names = {p.name for p in detail.identity}
    assert {"name", "uwi", "total_depth_m", "current_status"} <= identity_names

    assert {r.name for r in detail.relationships} == {"field", "operator"}


def test_get_type_not_found(engine: HenosisEngine) -> None:
    with pytest.raises(TypeNotFound):
        engine.get_type("NoSuchType")


def test_get_relationships_field_resolves_real_row(engine: HenosisEngine) -> None:
    result = engine.get_relationships("well:1", relationship="field")
    assert len(result.items) == 1
    assert result.items[0].target.id == "field:1"
    assert result.items[0].target.identity["name"] == "Moomba Field"


def test_get_relationships_inbound_resolves_from_graph(engine: HenosisEngine) -> None:
    # inbound is graph-backed (demo_dir syncs the edge index): the wells whose
    # `field` relationship points at field:1 are exactly the two Moomba wells.
    result = engine.get_relationships("field:1", direction="inbound")
    assert {item.target.identity["name"] for item in result.items} == MOOMBA_WELL_NAMES
