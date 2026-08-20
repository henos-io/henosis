"""Same fixture shape as tests/unit/serving/mcp/conftest.py's — a small
compiled project with a Field, a Basin, and a Well with a simple-FK
relationship to Field and an SCD2 temporal binding. Duplicated locally
rather than shared across test dirs, matching this repo's existing
per-directory fixture convention.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from henosis.ontology import store
from henosis.ontology.compiler import compile_project
from henosis.ontology.models import EntityType, Project
from henosis.serving.api.app import create_app


@pytest.fixture
def project_dir(tmp_path: Path) -> Path:
    project = Project.model_validate(
        {
            "type": "Project",
            "name": "p",
            "version": "0.1.0",
            "connections": {
                "db": {"type": "sqlite", "path": "test_data.db"},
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
            "documents": {
                "manual": {
                    "media_type": "application/pdf",
                    "data_source": {
                        "connection": "docs",
                        "path_template": "manuals/{entity_id}.pdf",
                    },
                },
                "log_suite": {"media_type": "application/x-las"},  # declared, unbound
            },
            "observations": {
                "water_cut": {"value_type": "float"},
                # Table-shaped, per-entity-column-filtered — same shape as
                # tests/unit/engine/test_engine.py's "tubing_pressure" fixture.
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

    docs_dir = tmp_path / "documents" / "manuals"
    docs_dir.mkdir(parents=True)
    (docs_dir / "well_1.pdf").write_bytes(b"%PDF-manual-for-well-1")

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
    con.execute("CREATE TABLE well_observations (well_id INTEGER, t TIMESTAMP, v REAL)")
    con.execute("INSERT INTO well_observations VALUES (1, '2026-06-01T00:00:00', 100.0)")
    con.execute("INSERT INTO well_observations VALUES (1, '2026-06-15T00:00:00', 150.0)")
    con.execute("INSERT INTO well_observations VALUES (1, '2026-07-01T00:00:00', 200.0)")
    con.commit()
    con.close()

    compile_project(
        project,
        {"Well": well_et, "Field": field_et, "Basin": basin_et},
        store.default_ontology_path(tmp_path),
    )
    return tmp_path


@pytest.fixture
def client(project_dir: Path):
    from fastapi.testclient import TestClient

    with TestClient(create_app(project_dir)) as c:
        yield c
