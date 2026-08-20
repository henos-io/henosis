"""pi_web_api slice 2 — a `tag_template` observation binding reads PI through
the ordinary engine surface (DEMO_SPEC.md §7).

Builds a minimal project whose Well identity comes from sqlite but whose
`gas_rate` observation is bound to a PI tag, then reads it via the engine
against the stdlib PI Web API mock. Proves the fetch → `con.register` view →
planner SQL seam end to end: get_observations, get_latest_observation, and a
derived-state `agg: latest` input (which routes through get_latest_observation).
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml
from _pi_server import pi_server

from henosis.engine.engine import HenosisEngine
from henosis.ontology import store
from henosis.ontology.compiler import compile_project
from henosis.ontology.loader import extract_project_and_entity_types, load_all_documents
from henosis.ontology.validator import validate_documents

_FROM = datetime(2020, 1, 1, tzinfo=UTC)
_TO = datetime.now(UTC) + timedelta(days=1)


def _write_pi_project(project_dir: Path, base_url: str) -> None:
    (project_dir / "models").mkdir(parents=True, exist_ok=True)
    (project_dir / "data").mkdir(parents=True, exist_ok=True)

    con = sqlite3.connect(project_dir / "data" / "entities.db")
    con.execute("CREATE TABLE wells (id INTEGER, name TEXT)")
    con.execute("INSERT INTO wells VALUES (1, 'Well 1')")
    con.commit()
    con.close()

    project = {
        "type": "Project",
        "name": "pi_demo",
        "version": "0.1.0",
        "connections": {
            "registry": {"type": "sqlite", "path": "data/entities.db"},
            "pi": {"type": "pi_web_api", "url": base_url},
        },
        "ontology": {"model_files": ["models/*.yaml"]},
    }
    (project_dir / "henosis.yaml").write_text(yaml.safe_dump(project, sort_keys=False))

    well = {
        "type": "EntityType",
        "name": "Well",
        "extends": "PhysicalAsset",
        "identity": {"name": {"type": "string", "required": True}},
        "observations": {
            "gas_rate": {
                "value_type": "float",
                "unit": "m3/d",
                "data_source": {
                    "connection": "pi",
                    "tag_template": "MOOMBA.WELL_{entity_id}.GAS_RATE",
                },
            }
        },
        "data_source": {
            "connection": "registry",
            "table": "wells",
            "id_column": "id",
            "id_prefix": "well:",
            "columns": {"identity.name": "name"},
        },
    }
    (project_dir / "models" / "well.yaml").write_text(yaml.safe_dump(well, sort_keys=False))


def _compile(project_dir: Path) -> None:
    docs = load_all_documents(project_dir)
    result = validate_documents(docs, project_dir=project_dir)
    assert result.ok, [f"{i.severity} {i.path}: {i.message}" for i in result.errors]
    project, entity_types = extract_project_and_entity_types(docs)
    assert project is not None
    compile_project(project, entity_types, store.default_ontology_path(project_dir))


def test_get_observations_reads_pi_tag(tmp_path: Path) -> None:
    with pi_server(days=7, base_value=400_000.0) as (base, _cfg):
        _write_pi_project(tmp_path, base)
        _compile(tmp_path)
        with HenosisEngine(tmp_path, read_only=True) as eng:
            res = eng.get_observations("well:1", "gas_rate", _FROM, _TO)
            assert res.value_type == "float"
            assert len(res.points) == 7
            # The mock series is base + i*1000, ascending -> ordered by ts.
            assert res.points[0].value == 400_000.0
            assert res.points[-1].value == 406_000.0


def test_get_latest_observation_reads_pi_value_endpoint(tmp_path: Path) -> None:
    with pi_server(days=7, base_value=400_000.0) as (base, _cfg):
        _write_pi_project(tmp_path, base)
        _compile(tmp_path)
        with HenosisEngine(tmp_path, read_only=True) as eng:
            latest = eng.get_latest_observation("well:1", "gas_rate")
            assert latest.value == 406_000.0  # last point of the mock series


def test_windowed_aggregation_over_pi_tag(tmp_path: Path) -> None:
    with pi_server(days=5, base_value=100.0) as (base, _cfg):
        _write_pi_project(tmp_path, base)
        _compile(tmp_path)
        with HenosisEngine(tmp_path, read_only=True) as eng:
            # values 100,1100,2100,3100,4100 -> mean 2100 over a daily bucket span
            res = eng.get_observations(
                "well:1", "gas_rate", _FROM, _TO, resolution="365d", aggregation="mean"
            )
            assert len(res.points) == 1
            assert res.points[0].value == 2100.0
