"""Shared fixture for the serving/mcp unit tests — a small compiled
project with a Field (no data_source, per gap #1), a Basin, and a Well
with a simple-FK relationship to Field and an SCD2 temporal binding.
Same fixture shape as tests/unit/engine/test_engine.py's, duplicated
locally rather than shared across test dirs, matching this repo's existing
per-directory fixture convention (e.g. sample_project_dir vs this one).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from henosis.engine.engine import HenosisEngine
from henosis.ontology import store
from henosis.ontology.compiler import compile_project
from henosis.ontology.models import EntityType, Project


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
    field_et = EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "Field",
            "extends": "Location",
            "identity": {"name": {"type": "string"}},
            "data_source": {
                "connection": "db",
                "table": "fields",
                "id_column": "id",
                "id_prefix": "field:",
                "columns": {"identity.name": "name"},
            },
        }
    )
    basin_et = EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "Basin",
            "extends": "Location",
            "identity": {"name": {"type": "string"}},
        }
    )
    well_et = EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "Well",
            "extends": "PhysicalAsset",
            "identity": {"name": {"type": "string"}},
            "state": {"status": {"value_type": "string"}},
            "observations": {"water_cut": {"value_type": "float"}},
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

    db_path = tmp_path / "test_data.db"
    con = sqlite3.connect(str(db_path))
    con.execute("CREATE TABLE fields (id INTEGER, name TEXT)")
    con.execute("INSERT INTO fields VALUES (1, 'Moomba')")
    con.execute(
        "CREATE TABLE wells (id INTEGER, name TEXT, status TEXT, field_id INTEGER, "
        "valid_from TIMESTAMP, valid_to TIMESTAMP)"
    )
    con.execute(
        "INSERT INTO wells VALUES (1, 'Well A', 'active', 1, '2020-01-01', '2021-01-01')"
    )
    con.execute("INSERT INTO wells VALUES (1, 'Well A', 'shut-in', 1, '2021-01-01', NULL)")
    con.execute("INSERT INTO wells VALUES (2, 'Well B', 'active', NULL, '2020-01-01', NULL)")
    con.commit()
    con.close()

    compile_project(
        project,
        {"Well": well_et, "Field": field_et, "Basin": basin_et},
        store.default_ontology_path(tmp_path),
    )
    return tmp_path


@pytest.fixture
def engine(project_dir: Path):
    with HenosisEngine(project_dir) as eng:
        yield eng
