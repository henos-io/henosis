from __future__ import annotations

from pathlib import Path

import pytest

from henosis.ontology.models import EntityType, Project
from henosis.ontology.probe import probe_expressions


def _project(project_dir: Path) -> Project:
    return Project.model_validate(
        {
            "type": "Project",
            "name": "p",
            "version": "0.1.0",
            "connections": {"db": {"type": "sqlite", "path": "test_data.db"}},
        }
    )


def test_probe_passes_for_valid_expr(sample_project_dir: Path) -> None:
    project = _project(sample_project_dir)
    et = EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "Well",
            "extends": "PhysicalAsset",
            "identity": {"depth_m": {"type": "float"}},
            "data_source": {
                "connection": "db",
                "table": "wells",
                "id_column": "id",
                "id_prefix": "well:",
                "columns": {"identity.depth_m": {"expr": "total_depth_ft * 0.3048"}},
            },
        }
    )
    issues = probe_expressions(project, {"Well": et}, sample_project_dir)
    assert issues == []


def test_probe_fails_for_bad_column_reference(sample_project_dir: Path) -> None:
    project = _project(sample_project_dir)
    et = EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "Well",
            "extends": "PhysicalAsset",
            "identity": {"depth_m": {"type": "float"}},
            "data_source": {
                "connection": "db",
                "table": "wells",
                "id_column": "id",
                "id_prefix": "well:",
                "columns": {"identity.depth_m": {"expr": "no_such_column * 2"}},
            },
        }
    )
    issues = probe_expressions(project, {"Well": et}, sample_project_dir)
    assert len(issues) == 1
    assert issues[0].severity == "error"
    assert "expr failed to validate" in issues[0].message


def test_probe_derived_from_expr_syntax_check(sample_project_dir: Path) -> None:
    project = _project(sample_project_dir)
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
                            }
                        },
                        "expr": "100 - not_a_declared_input",
                    },
                }
            },
        }
    )
    issues = probe_expressions(project, {"Well": et}, sample_project_dir)
    assert len(issues) == 1
    assert "derived_from.expr failed a syntax-only check" in issues[0].message


def _postgres_project() -> Project:
    return Project.model_validate(
        {
            "type": "Project",
            "name": "p",
            "version": "0.1.0",
            "connections": {
                "pg": {
                    "type": "postgres",
                    "host": "nonexistent-host-for-tests.invalid",
                    "database": "x",
                    "user": "u",
                    "password": "${HENOSIS_TEST_PG_PASSWORD}",
                }
            },
        }
    )


def _pg_entity_type() -> EntityType:
    return EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "Well",
            "extends": "PhysicalAsset",
            "identity": {"name": {"type": "string"}},
            "data_source": {
                "connection": "pg",
                "table": "wells",
                "id_column": "id",
                "id_prefix": "well:",
                "columns": {"identity.name": {"expr": "upper(name)"}},
            },
        }
    )


def test_probe_resolves_credential_before_attach(
    sample_project_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression test: probe.py's docstring claims it resolves ${VAR}
    credentials before ATTACH — this used to be false (nothing resolved
    templates anywhere). With the env var set, the resulting failure must
    be a genuine connection-level error (no real postgres server exists in
    this sandbox), not a credential error — proving resolution succeeded.
    """
    monkeypatch.setenv("HENOSIS_TEST_PG_PASSWORD", "hunter2")
    issues = probe_expressions(_postgres_project(), {"Well": _pg_entity_type()}, sample_project_dir)
    assert len(issues) == 1
    assert issues[0].severity == "warning"  # postgres is tier-2, best-effort
    assert "is not set" not in issues[0].message


def test_probe_reports_credential_error_when_env_var_missing(
    sample_project_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("HENOSIS_TEST_PG_PASSWORD", raising=False)
    issues = probe_expressions(_postgres_project(), {"Well": _pg_entity_type()}, sample_project_dir)
    assert len(issues) == 1
    assert "HENOSIS_TEST_PG_PASSWORD" in issues[0].message
    assert "is not set" in issues[0].message


def test_probe_skips_connection_type_with_no_registered_connector(sample_project_dir: Path) -> None:
    project = Project.model_validate(
        {
            "type": "Project",
            "name": "p",
            "version": "0.1.0",
            "connections": {"bq": {"type": "bigquery", "account": "x"}},
        }
    )
    et = EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "Well",
            "extends": "PhysicalAsset",
            "identity": {"name": {"type": "string"}},
            "data_source": {
                "connection": "bq",
                "table": "wells",
                "id_column": "id",
                "id_prefix": "well:",
                "columns": {"identity.name": {"expr": "upper(name)"}},
            },
        }
    )
    issues = probe_expressions(project, {"Well": et}, sample_project_dir)
    assert len(issues) == 1
    assert issues[0].severity == "info"
    assert "has no registered attach connector" in issues[0].message


def test_probe_snowflake_is_best_effort(sample_project_dir: Path) -> None:
    """Proves probe_tier is read straight off the shared connector object
    (`SnowflakeConnector.probe_tier == "best_effort"`) with zero probe.py
    changes needed to add this coverage — mirrors the postgres test above."""
    project = Project.model_validate(
        {
            "type": "Project",
            "name": "p",
            "version": "0.1.0",
            "connections": {
                "sf": {
                    "type": "snowflake",
                    "account": "nonexistent-account-for-tests",
                    "database": "x",
                }
            },
        }
    )
    et = EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "Well",
            "extends": "PhysicalAsset",
            "identity": {"name": {"type": "string"}},
            "data_source": {
                "connection": "sf",
                "table": "wells",
                "id_column": "id",
                "id_prefix": "well:",
                "columns": {"identity.name": {"expr": "upper(name)"}},
            },
        }
    )
    issues = probe_expressions(project, {"Well": et}, sample_project_dir)
    assert len(issues) == 1
    assert issues[0].severity == "warning"
    assert "could not attach connection" in issues[0].message
