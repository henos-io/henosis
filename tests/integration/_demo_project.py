"""A small, self-contained henosis project with a fixed sqlite dataset, for
integration tests that need stable, known values rather than the evolving
`examples/halcyon_basin` demo (whose synthetic seed data legitimately changes).

Three relational EntityTypes — Operator, Field, Well — exercise: list_types,
get_type (relationships + expr-mapped identity), get_entity (expr transforms),
list/count agreement, outbound relationships, graph-backed inbound
relationships, and the "wells in a field, with status" workflow.

Fixed data (never regenerated randomly):

    operators : operator:1  Example Gas Co
    fields    : field:1  Arlen Field   · field:2  Glass Lake Field
    wells     : well:1  Arlen 12   (field:1, PRODN)
                well:2  Arlen 15   (field:1, PRODN)
                well:3  Glass Lake 1  (field:2, SUSP)
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import yaml

from henosis.ontology import store
from henosis.ontology.compiler import compile_project
from henosis.ontology.loader import extract_project_and_entity_types, load_all_documents
from henosis.ontology.validator import validate_documents

TYPE_NAMES = {"Operator", "Field", "Well"}
WELL_TOTAL = 3
ARLEN_WELL_NAMES = {"Arlen 12", "Arlen 15"}

_PROJECT = {
    "type": "Project",
    "name": "demo",
    "version": "0.1.0",
    "connections": {"db": {"type": "sqlite", "path": "data/demo.db"}},
    "ontology": {"model_files": ["models/*.yaml"]},
}

_OPERATOR = {
    "type": "EntityType",
    "name": "Operator",
    "extends": "Actor",
    "identity": {"name": {"type": "string", "required": True, "unique": True}},
    "data_source": {
        "connection": "db",
        "table": "operators",
        "id_column": "id",
        "id_prefix": "operator:",
        "columns": {"identity.name": "name"},
    },
}

_FIELD = {
    "type": "EntityType",
    "name": "Field",
    "extends": "Location",
    "identity": {"name": {"type": "string", "required": True, "unique": True}},
    "relationships": {
        "operator": {"target": "Operator", "cardinality": "one", "temporal": False},
        # Reverse of Well.field, so a Field can be traversed to its wells and
        # inbound (graph-backed) resolution has a named binding.
        "wells": {
            "target": "Well",
            "cardinality": "many",
            "temporal": False,
            "inverse": "field",
        },
    },
    "data_source": {
        "connection": "db",
        "table": "fields",
        "id_column": "id",
        "id_prefix": "field:",
        "columns": {"identity.name": "name"},
        "relationships": {
            "operator": {"column": "operator_id", "id_prefix": "operator:"},
            "wells": {
                "via_table": "wells",
                "via_from_column": "field_id",
                "via_to_column": "id",
                "via_from_prefix": "field:",
                "via_to_prefix": "well:",
            },
        },
    },
}

_WELL = {
    "type": "EntityType",
    "name": "Well",
    "extends": "PhysicalAsset",
    "identity": {
        "name": {"type": "string", "required": True, "unique": True},
        "uwi": {"type": "string", "unique": True},
        "total_depth_m": {"type": "float", "unit": "metre"},
        "current_status": {"type": "string"},
    },
    "relationships": {
        "field": {"target": "Field", "cardinality": "one", "temporal": False},
        "operator": {"target": "Operator", "cardinality": "one", "temporal": False},
    },
    "data_source": {
        "connection": "db",
        "table": "wells",
        "id_column": "id",
        "id_prefix": "well:",
        "columns": {
            "identity.name": "name",
            "identity.uwi": "uwi",
            "identity.total_depth_m": {"expr": "total_depth_ft * 0.3048"},
            "identity.current_status": {
                "expr": "CASE status_code WHEN 'PRODN' THEN 'production' "
                "WHEN 'SUSP' THEN 'suspended' ELSE 'unknown' END"
            },
        },
        "relationships": {
            "field": {"column": "field_id", "id_prefix": "field:"},
            "operator": {"column": "operator_id", "id_prefix": "operator:"},
        },
    },
}


def _build_sqlite(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db_path)
    try:
        con.executescript(
            """
            CREATE TABLE operators (id INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE fields (id INTEGER PRIMARY KEY, name TEXT, operator_id INTEGER);
            CREATE TABLE wells (
                id INTEGER PRIMARY KEY, name TEXT, uwi TEXT, total_depth_ft REAL,
                status_code TEXT, field_id INTEGER, operator_id INTEGER
            );
            """
        )
        con.execute("INSERT INTO operators VALUES (1, 'Example Gas Co')")
        con.executemany(
            "INSERT INTO fields VALUES (?, ?, ?)",
            [(1, "Arlen Field", 1), (2, "Glass Lake Field", 1)],
        )
        con.executemany(
            "INSERT INTO wells VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (1, "Arlen 12", "DEMO-AR012", 8202.1, "PRODN", 1, 1),
                (2, "Arlen 15", "DEMO-AR015", 7500.0, "PRODN", 1, 1),
                (3, "Glass Lake 1", "DEMO-GL001", 3000.0, "SUSP", 2, 1),
            ],
        )
        con.commit()
    finally:
        con.close()


def write_demo_project(project_dir: Path) -> None:
    """Write henosis.yaml + models + the fixed sqlite db under `project_dir`."""
    (project_dir / "models").mkdir(parents=True, exist_ok=True)
    (project_dir / "henosis.yaml").write_text(yaml.safe_dump(_PROJECT, sort_keys=False))
    for model in (_OPERATOR, _FIELD, _WELL):
        (project_dir / "models" / f"{model['name'].lower()}.yaml").write_text(
            yaml.safe_dump(model, sort_keys=False)
        )
    _build_sqlite(project_dir / "data" / "demo.db")


def compile_demo(project_dir: Path) -> None:
    docs = load_all_documents(project_dir)
    result = validate_documents(docs, project_dir=project_dir)
    assert result.ok, [f"{i.severity} {i.path}: {i.message}" for i in result.errors]
    project, entity_types = extract_project_and_entity_types(docs)
    assert project is not None
    compile_project(project, entity_types, store.default_ontology_path(project_dir))
