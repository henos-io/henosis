"""Polymorphic (multi-target) relationships — a `feeds` link whose instances
point at *different* EntityTypes row-by-row (henosis_spec.md § relationships).

Models a minimal Cooper-Basin-shaped flow: a flowline feeds a trunkline
(Pipeline → Pipeline) and the trunkline terminates at the plant
(Pipeline → Plant), all under one `feeds` relationship. Verifies the whole
path — compile, get_type, graph sync, network trace, and the live
get_relationships hydration — resolves the mixed target types from the
fully-qualified FK ids alone.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from henosis.engine.engine import HenosisEngine
from henosis.ontology import store
from henosis.ontology.compiler import compile_project
from henosis.ontology.models import EntityType, Project
from henosis.ontology.validator import _check_relationship_targets


def _pipeline_et() -> EntityType:
    return EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "Pipeline",
            "extends": "PhysicalAsset",
            "identity": {"name": {"type": "string"}},
            # Polymorphic: a segment feeds the next Pipeline OR the terminal Plant.
            "relationships": {
                "feeds": {
                    "target": ["Pipeline", "Plant"],
                    "cardinality": "one",
                    "kind": "network",
                    "inverse": "fed_by",
                }
            },
            "data_source": {
                "connection": "db",
                "table": "pipelines",
                "id_column": "id",
                "id_prefix": "pipeline:",
                "columns": {"identity.name": "name"},
                # No id_prefix on the binding — feeds_id holds a fully-qualified id.
                "relationships": {"feeds": {"column": "feeds_id"}},
            },
        }
    )


def _plant_et() -> EntityType:
    return EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "Plant",
            "extends": "PhysicalAsset",
            "identity": {"name": {"type": "string"}},
            "data_source": {
                "connection": "db",
                "table": "plants",
                "id_column": "id",
                "id_prefix": "plant:",
                "columns": {"identity.name": "name"},
            },
        }
    )


@pytest.fixture
def project_dir(tmp_path: Path) -> Path:
    project = Project.model_validate(
        {
            "type": "Project",
            "name": "p",
            "version": "0.1.0",
            "connections": {"db": {"type": "sqlite", "path": "test_data.db"}},
        }
    )
    con = sqlite3.connect(str(tmp_path / "test_data.db"))
    con.execute("CREATE TABLE plants (id TEXT, name TEXT)")
    con.execute("INSERT INTO plants VALUES ('moomba', 'Moomba Plant')")
    con.execute("CREATE TABLE pipelines (id INTEGER, name TEXT, feeds_id TEXT)")
    con.executemany(
        "INSERT INTO pipelines VALUES (?, ?, ?)",
        [
            (1, "Big Lake 3 Flowline", "pipeline:2"),        # flowline → trunkline
            (2, "Big Lake to Moomba Trunkline", "plant:moomba"),  # trunkline → PLANT
            (3, "Moomba to Adelaide", None),                 # export line — feeds nothing
        ],
    )
    con.commit()
    con.close()

    compile_project(
        project,
        {"Pipeline": _pipeline_et(), "Plant": _plant_et()},
        store.default_ontology_path(tmp_path),
    )
    return tmp_path


def test_get_type_exposes_polymorphic_targets(project_dir: Path) -> None:
    with HenosisEngine(project_dir) as eng:
        detail = eng.get_type("Pipeline")
        feeds = next(r for r in detail.relationships if r.name == "feeds")
        assert feeds.target_types == ["Pipeline", "Plant"]
        assert feeds.target_type == "Pipeline"  # primary, back-compat
        assert feeds.kind == "network"


def test_outbound_relationship_resolves_each_target_type(project_dir: Path) -> None:
    with HenosisEngine(project_dir) as eng:
        # Pipeline → Plant hop: the qualified id names its own type.
        to_plant = eng.get_relationships("pipeline:2", relationship="feeds")
        assert [(i.target.type, i.target.id) for i in to_plant.items] == [
            ("Plant", "plant:moomba")
        ]
        # Pipeline → Pipeline hop under the SAME relationship.
        to_pipe = eng.get_relationships("pipeline:1", relationship="feeds")
        assert [(i.target.type, i.target.id) for i in to_pipe.items] == [
            ("Pipeline", "pipeline:2")
        ]


def test_target_type_filter_uses_resolved_type(project_dir: Path) -> None:
    with HenosisEngine(project_dir) as eng:
        rels = eng.get_relationships("pipeline:2", relationship="feeds", target_type="Well")
        assert rels.items == []
        got = eng.get_relationships("pipeline:2", relationship="feeds", target_type="Plant")
        assert [i.target.id for i in got.items] == ["plant:moomba"]


def test_network_trace_spans_mixed_types(project_dir: Path) -> None:
    with HenosisEngine(project_dir, read_only=False) as eng:
        eng.sync()
        g = eng.network_graph(relationship="feeds")
        node_types = {n.id: n.entity_type for n in g.nodes}
        # The flow reaches the Plant through the trunkline, all via `feeds`.
        assert node_types["plant:moomba"] == "Plant"
        assert node_types["pipeline:2"] == "Pipeline"
        assert ("pipeline:2", "plant:moomba", "feeds") in {
            (e.from_id, e.to_id, e.relationship) for e in g.edges
        }


def test_inbound_relationship_from_plant(project_dir: Path) -> None:
    with HenosisEngine(project_dir, read_only=False) as eng:
        eng.sync()
        inbound = eng.get_relationships("plant:moomba", direction="inbound")
        # The trunkline that feeds the plant shows as an inbound referrer.
        assert [i.target.id for i in inbound.items] == ["pipeline:2"]


def test_validator_rejects_prefix_on_polymorphic_binding(tmp_path: Path) -> None:
    et = EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "Pipeline",
            "extends": "PhysicalAsset",
            "identity": {"name": {"type": "string"}},
            "relationships": {
                "feeds": {"target": ["Pipeline", "Plant"], "inverse": "fed_by", "kind": "network"}
            },
            "data_source": {
                "connection": "db",
                "table": "pipelines",
                "id_column": "id",
                "id_prefix": "pipeline:",
                "columns": {"identity.name": "name"},
                # Illegal: a prefix on a polymorphic binding.
                "relationships": {"feeds": {"column": "feeds_id", "id_prefix": "pipeline:"}},
            },
        }
    )
    entity_types = {"Pipeline": et, "Plant": _plant_et()}
    doc_by_name = {n: SimpleNamespace(source_path="mem") for n in entity_types}
    issues = _check_relationship_targets(entity_types, doc_by_name)
    assert any("polymorphic" in i.message and "id_prefix" in i.message for i in issues)
