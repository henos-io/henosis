"""Actions (H3 prototype): a declared `actions:` verb dispatched against a
DuckDB ATTACH-catalog connection via the connector's execute mechanism.

End-to-end runnable against sqlite (a local, writable ATTACH catalog — no
live server needed), plus unit coverage of the postgres/mysql remote
`_execute` pass-through SQL that has no CI-available server, mirroring the
existing postgres connector tests.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from henosis.connectors import duckdb_ext
from henosis.engine.engine import HenosisEngine
from henosis.engine.types import (
    ActionNotSupported,
    ActionParameterError,
    FieldNotFound,
)
from henosis.ontology.compiler import compile_project
from henosis.ontology.models import EntityType, Project
from henosis.ontology.store import default_ontology_path


@pytest.fixture
def project_dir(tmp_path: Path) -> Path:
    project = Project.model_validate(
        {
            "type": "Project",
            "name": "p",
            "version": "0.1.0",
            "connections": {
                "db": {"type": "sqlite", "path": "cmms.db"},
                # A non-catalog connection, to prove actions reject it.
                "files": {"type": "parquet_directory", "path": "obs"},
            },
        }
    )
    well_et = EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "Well",
            "extends": "PhysicalAsset",
            "identity": {"name": {"type": "string"}},
            "observations": {
                # Table-shaped observation, so an action input can read it back
                # via the same Form A path as a derived state property.
                "gas_rate": {
                    "value_type": "float",
                    "data_source": {
                        "connection": "db",
                        "table": "well_readings",
                        "entity_id_column": "well_id",
                        "timestamp_column": "t",
                        "value_column": "v",
                    },
                },
            },
            "relationships": {
                "feeds": {"target": "Pipeline", "cardinality": "one", "temporal": False},
            },
            "data_source": {
                "connection": "db",
                "table": "wells",
                "id_column": "id",
                "id_prefix": "well:",
                "columns": {"identity.name": "name"},
                "relationships": {
                    "feeds": {"column": "pipeline_id", "id_prefix": "pipeline:"},
                },
            },
            "actions": {
                # Form C (traverse): pull the downstream pipeline's flow_rate by
                # hopping the outbound `feeds` relationship — a related entity's
                # observation, resolved by the engine.
                "snapshot_downstream": {
                    "inputs": {
                        "pipeline_flow": {
                            "traverse": "feeds",
                            "observation": "flow_rate",
                            "agg": "sum",
                            "default": 0,
                        }
                    },
                    "data_source": {
                        "connection": "db",
                        "execute": (
                            "INSERT INTO db.downstream_flow (well_id, flow) "
                            "VALUES ({entity_raw_id}, {pipeline_flow})"
                        ),
                    },
                },
                # Engine-resolved input: latest_gas comes from this well's own
                # gas_rate observation, not from the caller.
                "snapshot_gas": {
                    "inputs": {
                        "latest_gas": {
                            "observation": "gas_rate",
                            "window": "7d",
                            "agg": "avg",
                            "default": 0,
                        }
                    },
                    "data_source": {
                        "connection": "db",
                        "execute": (
                            "INSERT INTO db.gas_snapshots (well_id, gas_rate) "
                            "VALUES ({entity_raw_id}, {latest_gas})"
                        ),
                    },
                },
                # The worked H3 example: raise a CMMS work order for this asset.
                "raise_work_order": {
                    "description": "Raise a maintenance work order against this well.",
                    "parameters": {
                        "priority": {"type": "string", "required": True},
                        "note": {"type": "string"},
                    },
                    "data_source": {
                        "connection": "db",
                        "execute": (
                            "INSERT INTO db.work_orders (well_id, priority, note) "
                            "VALUES ({entity_id}, {priority}, {note})"
                        ),
                    },
                },
                "shut_in": {
                    "approval": "required",
                    "parameters": {"priority": {"type": "string", "required": True}},
                    "data_source": {
                        "connection": "db",
                        "execute": (
                            "INSERT INTO db.work_orders (well_id, priority, note) "
                            "VALUES ({entity_id}, {priority}, 'shut in')"
                        ),
                    },
                },
                # Bound to a non-catalog connection — must raise ActionNotSupported.
                "bad_action": {
                    "data_source": {"connection": "files", "execute": "noop"},
                },
            },
        }
    )

    pipeline_et = EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "Pipeline",
            "extends": "PhysicalAsset",
            "identity": {"name": {"type": "string"}},
            "observations": {
                "flow_rate": {
                    "value_type": "float",
                    "data_source": {
                        "connection": "db",
                        "table": "pipe_readings",
                        "entity_id_column": "pipeline_id",
                        "timestamp_column": "t",
                        "value_column": "v",
                    },
                },
            },
            "data_source": {
                "connection": "db",
                "table": "pipelines",
                "id_column": "id",
                "id_prefix": "pipeline:",
                "columns": {"identity.name": "name"},
            },
        }
    )

    db_path = tmp_path / "cmms.db"
    con = sqlite3.connect(str(db_path))
    con.execute("CREATE TABLE wells (id TEXT, name TEXT, pipeline_id TEXT)")
    con.execute("INSERT INTO wells VALUES ('arlen-12', 'Arlen 12', 'gl-1')")
    con.execute("CREATE TABLE work_orders (well_id TEXT, priority TEXT, note TEXT)")
    # Backs Well.gas_rate — a recent reading so it falls inside the 7d input
    # window; the snapshot action reads it back through Form A.
    con.execute("CREATE TABLE well_readings (well_id TEXT, t TIMESTAMP, v DOUBLE)")
    now_minus_hour = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    con.execute(
        "INSERT INTO well_readings VALUES (?, ?, ?)", ("arlen-12", now_minus_hour, 428000.0)
    )
    con.execute("CREATE TABLE gas_snapshots (well_id TEXT, gas_rate REAL)")
    # Downstream pipeline + its flow reading, backing the traverse input.
    con.execute("CREATE TABLE pipelines (id TEXT, name TEXT)")
    con.execute("INSERT INTO pipelines VALUES ('gl-1', 'Gathering Line 1')")
    con.execute("CREATE TABLE pipe_readings (pipeline_id TEXT, t TIMESTAMP, v DOUBLE)")
    con.execute("INSERT INTO pipe_readings VALUES (?, ?, ?)", ("gl-1", now_minus_hour, 305000.0))
    con.execute("CREATE TABLE downstream_flow (well_id TEXT, flow REAL)")
    con.commit()
    con.close()

    compile_project(
        project, {"Well": well_et, "Pipeline": pipeline_et}, default_ontology_path(tmp_path)
    )
    return tmp_path


def _work_orders(engine: HenosisEngine) -> list[tuple]:
    return engine._session.con.execute(
        "SELECT well_id, priority, note FROM db.work_orders ORDER BY well_id"
    ).fetchall()


def test_action_writes_to_source(project_dir: Path) -> None:
    # Actions write to a source catalog, so the session is opened writable.
    with HenosisEngine(project_dir, read_only=False) as engine:
        result = engine.perform_action(
            "raise_work_order",
            "well:arlen-12",
            {"priority": "high", "note": "vibration on pump"},
        )
        assert result.ok
        assert result.connection == "db"
        assert result.action == "raise_work_order"
        assert _work_orders(engine) == [("well:arlen-12", "high", "vibration on pump")]


def test_unsupplied_optional_placeholder_raises(project_dir: Path) -> None:
    # Prototype limitation: the `execute` statement references {note}, but a
    # placeholder with no bound value (an optional param that wasn't supplied)
    # errors rather than substituting NULL — a real productionization gap.
    with HenosisEngine(project_dir, read_only=False) as engine:
        with pytest.raises(ActionParameterError, match="note"):
            engine.perform_action("raise_work_order", "well:arlen-12", {"priority": "low"})


def test_missing_required_param_raises(project_dir: Path) -> None:
    with HenosisEngine(project_dir, read_only=False) as engine:
        with pytest.raises(ActionParameterError, match="priority"):
            engine.perform_action("raise_work_order", "well:arlen-12", {})


def test_unknown_param_raises(project_dir: Path) -> None:
    with HenosisEngine(project_dir, read_only=False) as engine:
        with pytest.raises(ActionParameterError, match="unknown"):
            engine.perform_action(
                "raise_work_order", "well:arlen-12", {"priority": "high", "bogus": 1}
            )


def test_unknown_action_raises(project_dir: Path) -> None:
    with HenosisEngine(project_dir, read_only=False) as engine:
        with pytest.raises(FieldNotFound):
            engine.perform_action("no_such_action", "well:arlen-12", {})


def test_subject_type_not_in_target_raises(project_dir: Path) -> None:
    # raise_work_order is entity-scoped (subject.target == [Well]); a subject
    # whose resolved type isn't in the target is rejected as a parameter error.
    with HenosisEngine(project_dir, read_only=False) as engine:
        with pytest.raises(ActionParameterError):
            engine.perform_action("raise_work_order", "pipeline:gl-1", {"priority": "high"})


def test_non_catalog_connection_rejected(project_dir: Path) -> None:
    with HenosisEngine(project_dir, read_only=False) as engine:
        with pytest.raises(ActionNotSupported):
            engine.perform_action("bad_action", "well:arlen-12", {})


def test_string_literal_escaping_is_injection_safe(project_dir: Path) -> None:
    with HenosisEngine(project_dir, read_only=False) as engine:
        engine.perform_action(
            "raise_work_order",
            "well:arlen-12",
            {"priority": "urgent", "note": "O'Brien's rig"},
        )
        assert _work_orders(engine) == [("well:arlen-12", "urgent", "O'Brien's rig")]


# --- list_actions / describe_action (declared-action discovery) --------------


def test_list_actions_returns_parameter_schema(project_dir: Path) -> None:
    with HenosisEngine(project_dir) as engine:
        actions = {a.name: a for a in engine.list_actions()}
        # Every declared action is surfaced (in name order from the store).
        assert set(actions) == {
            "bad_action",
            "raise_work_order",
            "shut_in",
            "snapshot_downstream",
            "snapshot_gas",
        }
        rwo = actions["raise_work_order"]
        # An entity-scoped action desugars to owner_type=Well, subject_target=[Well].
        assert rwo.owner_type == "Well"
        assert rwo.subject_target == ["Well"]
        assert rwo.subject_required is True
        assert rwo.form == "execute"
        assert rwo.description == "Raise a maintenance work order against this well."
        # Parameters keep declaration order with their type/required flags — the
        # form renders straight off this.
        assert [p.name for p in rwo.parameters] == ["priority", "note"]
        params = {p.name: p for p in rwo.parameters}
        assert params["priority"].type == "string"
        assert params["priority"].required is True
        assert params["note"].required is False
        # The routing target (connection/execute) is never exposed to the caller.
        assert not hasattr(rwo, "data_source")


def test_list_actions_filters_by_subject_type(project_dir: Path) -> None:
    with HenosisEngine(project_dir) as engine:
        well_actions = {a.name for a in engine.list_actions("Well")}
        assert "raise_work_order" in well_actions
        # No action here declares Pipeline as a subject.target.
        assert engine.list_actions("Pipeline") == []


def test_describe_action_matches_list(project_dir: Path) -> None:
    with HenosisEngine(project_dir) as engine:
        info = engine.describe_action("raise_work_order")
        assert info.name == "raise_work_order"
        assert [p.name for p in info.parameters] == ["priority", "note"]


def test_describe_unknown_action_raises(project_dir: Path) -> None:
    with HenosisEngine(project_dir) as engine:
        with pytest.raises(FieldNotFound):
            engine.describe_action("no_such_action")


# --- engine-resolved inputs (Form A: own-entity observation aggregate) ---


def test_action_input_resolves_from_observation(project_dir: Path) -> None:
    with HenosisEngine(project_dir, read_only=False) as engine:
        result = engine.perform_action("snapshot_gas", "well:arlen-12")
        assert result.ok
        assert result.rows_affected == 1
        row = engine._session.con.execute(
            "SELECT well_id, gas_rate FROM db.gas_snapshots"
        ).fetchone()
        # The action wrote the value read live from Well.gas_rate — never passed in.
        assert row == ("arlen-12", 428000.0)


def test_traverse_input_pulls_related_entity_observation(project_dir: Path) -> None:
    with HenosisEngine(project_dir, read_only=False) as engine:
        result = engine.perform_action("snapshot_downstream", "well:arlen-12")
        assert result.ok
        row = engine._session.con.execute("SELECT well_id, flow FROM db.downstream_flow").fetchone()
        # Value hopped Well.feeds -> Pipeline.flow_rate, resolved by the engine.
        assert row == ("arlen-12", 305000.0)


# --- top-level Action with a polymorphic subject (Well | Pipeline) -----------


@pytest.fixture
def poly_project_dir(tmp_path: Path) -> Path:
    """A top-level `Action` (not declared under any EntityType) whose subject
    may be a Well OR a Pipeline — the same verb dispatched against two
    different subject types."""
    from henosis.ontology.models import Action

    project = Project.model_validate(
        {
            "type": "Project",
            "name": "p",
            "version": "0.1.0",
            "connections": {"db": {"type": "sqlite", "path": "cmms.db"}},
        }
    )
    common = {
        "type": "EntityType",
        "extends": "PhysicalAsset",
        "identity": {"name": {"type": "string"}},
    }
    well_et = EntityType.model_validate(
        {
            **common,
            "name": "Well",
            "data_source": {
                "connection": "db",
                "table": "wells",
                "id_column": "id",
                "id_prefix": "well:",
                "columns": {"identity.name": "name"},
            },
        }
    )
    pipeline_et = EntityType.model_validate(
        {
            **common,
            "name": "Pipeline",
            "data_source": {
                "connection": "db",
                "table": "pipelines",
                "id_column": "id",
                "id_prefix": "pipeline:",
                "columns": {"identity.name": "name"},
            },
        }
    )
    # Subject is polymorphic → only {subject_id} (the full id) is bindable;
    # {subject_raw_id} would be a compile error (no single prefix to strip).
    raise_order = Action.model_validate(
        {
            "type": "Action",
            "name": "raise_order",
            "subject": {"target": ["Well", "Pipeline"], "required": True},
            "parameters": {"priority": {"type": "string", "required": True}},
            "data_source": {
                "connection": "db",
                "execute": "INSERT INTO db.asset_orders (asset_id, priority) "
                "VALUES ({subject_id}, {priority})",
            },
        }
    )

    db_path = tmp_path / "cmms.db"
    con = sqlite3.connect(str(db_path))
    con.execute("CREATE TABLE wells (id TEXT, name TEXT)")
    con.execute("INSERT INTO wells VALUES ('arlen-12', 'Arlen 12')")
    con.execute("CREATE TABLE pipelines (id TEXT, name TEXT)")
    con.execute("INSERT INTO pipelines VALUES ('gl-1', 'Gathering Line 1')")
    con.execute("CREATE TABLE asset_orders (asset_id TEXT, priority TEXT)")
    con.commit()
    con.close()

    compile_project(
        project,
        {"Well": well_et, "Pipeline": pipeline_et},
        default_ontology_path(tmp_path),
        [raise_order],
    )
    return tmp_path


def test_polymorphic_action_dispatches_against_either_subject_type(poly_project_dir: Path) -> None:
    with HenosisEngine(poly_project_dir, read_only=False) as engine:
        # The SAME action, once against a Well subject, once against a Pipeline.
        r1 = engine.perform_action("raise_order", "well:arlen-12", {"priority": "high"})
        r2 = engine.perform_action("raise_order", "pipeline:gl-1", {"priority": "routine"})
        assert r1.ok and r1.subject_type == "Well"
        assert r2.ok and r2.subject_type == "Pipeline"
        rows = engine._session.con.execute(
            "SELECT asset_id, priority FROM db.asset_orders ORDER BY asset_id"
        ).fetchall()
        assert rows == [("pipeline:gl-1", "routine"), ("well:arlen-12", "high")]


def test_input_name_cannot_be_reserved() -> None:
    with pytest.raises(ValidationError, match="reserved"):
        EntityType.model_validate(
            {
                "type": "EntityType",
                "name": "Well",
                "extends": "PhysicalAsset",
                "actions": {
                    "a": {
                        "inputs": {
                            "entity_id": {
                                "observation": "x",
                                "window": "1d",
                                "agg": "avg",
                                "default": 0,
                            }
                        },
                        "data_source": {"connection": "db", "execute": "noop"},
                    }
                },
            }
        )


def test_param_and_input_name_cannot_clash() -> None:
    with pytest.raises(ValidationError, match="both a parameter and an input"):
        EntityType.model_validate(
            {
                "type": "EntityType",
                "name": "Well",
                "extends": "PhysicalAsset",
                "actions": {
                    "a": {
                        "parameters": {"v": {"type": "float"}},
                        "inputs": {
                            "v": {"observation": "x", "window": "1d", "agg": "avg", "default": 0}
                        },
                        "data_source": {"connection": "db", "execute": "noop"},
                    }
                },
            }
        )


# --- postgres/mysql remote `_execute` pass-through (no live server; SQL-gen only) ---


def test_postgres_build_execute_sql() -> None:
    connector = duckdb_ext.get_connector("postgres")
    sql = connector.build_execute_sql("cmms", "CALL raise('well:1', 'high')")
    assert sql == "CALL postgres_execute('cmms', 'CALL raise(''well:1'', ''high'')')"


def test_mysql_build_execute_sql() -> None:
    connector = duckdb_ext.get_connector("mysql")
    sql = connector.build_execute_sql("cmms", "CALL raise(1)")
    assert sql == "CALL mysql_execute('cmms', 'CALL raise(1)')"


def test_parquet_connector_has_no_execute() -> None:
    connector = duckdb_ext.get_connector("parquet_directory")
    assert connector.supports_actions is False
    with pytest.raises(NotImplementedError):
        connector.build_execute_sql("x", "noop")


def test_approval_required_queues_until_approved(project_dir: Path) -> None:
    with HenosisEngine(project_dir, read_only=False) as engine:
        result = engine.perform_action(
            "shut_in", "well:arlen-12", {"priority": "high"}, requested_by="agent"
        )
        assert result.status == "pending_approval"
        assert result.request_id
        assert _work_orders(engine) == []
        pending = engine.list_action_requests(status="pending")
        assert [r["id"] for r in pending] == [result.request_id]
        assert pending[0]["requested_by"] == "agent"

        done = engine.decide_action_request(result.request_id, True, decided_by="chris")
        assert done["status"] == "done"
        assert done["decided_by"] == "chris"
        assert _work_orders(engine) == [("well:arlen-12", "high", "shut in")]
        with pytest.raises(ActionParameterError, match="not pending"):
            engine.decide_action_request(result.request_id, True)


def test_rejected_request_never_runs(project_dir: Path) -> None:
    with HenosisEngine(project_dir, read_only=False) as engine:
        result = engine.perform_action("shut_in", "well:arlen-12", {"priority": "low"})
        rejected = engine.decide_action_request(result.request_id, False, note="not now")
        assert rejected["status"] == "rejected"
        assert _work_orders(engine) == []


def test_queued_request_validates_params_up_front(project_dir: Path) -> None:
    with HenosisEngine(project_dir, read_only=False) as engine:
        with pytest.raises(ActionParameterError, match="priority"):
            engine.perform_action("shut_in", "well:arlen-12", {})
        assert engine.list_action_requests() == []


def test_direct_actions_are_logged(project_dir: Path) -> None:
    with HenosisEngine(project_dir, read_only=False) as engine:
        result = engine.perform_action(
            "raise_work_order", "well:arlen-12", {"priority": "high", "note": "x"}
        )
        [record] = engine.list_action_requests(subject_id="well:arlen-12")
        assert record["id"] == result.request_id
        assert record["status"] == "done"
        assert record["rows_affected"] == 1


def test_list_actions_reports_approval(project_dir: Path) -> None:
    with HenosisEngine(project_dir) as engine:
        by_name = {a.name: a for a in engine.list_actions()}
        assert by_name["shut_in"].approval == "required"
        assert by_name["raise_work_order"].approval == "none"


def test_action_writes_through_a_read_only_engine(project_dir: Path) -> None:
    # `henosis serve` opens the engine read-only; a write action still reaches the source.
    with HenosisEngine(project_dir) as engine:
        result = engine.perform_action(
            "raise_work_order", "well:arlen-12", {"priority": "high", "note": "x"}
        )
        assert result.ok and result.rows_affected == 1
    con = sqlite3.connect(str(project_dir / "cmms.db"))
    assert con.execute("SELECT well_id, priority FROM work_orders").fetchall() == [
        ("well:arlen-12", "high")
    ]
    con.close()
