"""REST action route: POST /v1/entities/{type}/{id}/actions/{action} — the
Canvas recommendation widget's Approve button dispatches a declared action
through this route, the same handler the MCP `perform_action` tool calls.

henosis never writes: `perform_action` *dispatches a handler* (here a `python`
logic component; a stored-procedure `execute` is the other shape). The
component runs on a read-only engine façade and writes only the store it owns
— so this route works against the ordinary read-only served engine. Engine-
level dispatch is covered in tests/unit/engine/test_actions.py and
tests/unit/components/test_components.py; this file verifies the route wiring,
param pass-through, and error→status mapping.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from henosis.components import (
    ComponentContext,
    ComponentResult,
    register_component,
)
from henosis.components.registry import unregister_component
from henosis.ontology import store
from henosis.ontology.compiler import compile_project
from henosis.ontology.models import EntityType, Project
from henosis.serving.api.app import create_app


class _WorkOrderComponent:
    """A worked handler: reads nothing here, writes the store it owns. Whatever
    it writes is the component's business, not henosis's (Principle 1)."""

    def run(self, ctx: ComponentContext) -> ComponentResult:
        writer = ctx.output("work_order_runs")
        writer.write([{"well": ctx.job.entity_id, "priority": ctx.job.params.get("priority")}])
        n = writer.commit()
        return ComponentResult(
            run_id=ctx.job.run_id,
            status="completed",
            output_store="work_order_runs",
            rows_written=n,
        )


@pytest.fixture
def registered():
    register_component("work_order", _WorkOrderComponent)
    yield
    unregister_component("work_order")


@pytest.fixture
def project_dir(tmp_path: Path) -> Path:
    project = Project.model_validate(
        {
            "type": "Project",
            "name": "p",
            "version": "0.1.0",
            "connections": {"db": {"type": "sqlite", "path": "src.db"}},
        }
    )
    well_et = EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "Well",
            "extends": "PhysicalAsset",
            "identity": {"name": {"type": "string"}},
            "data_source": {
                "connection": "db",
                "table": "wells",
                "id_column": "id",
                "id_prefix": "well:",
                "columns": {"identity.name": "name"},
            },
            "actions": {
                # Form 3 (`python`): dispatch a logic component. No connection —
                # the component runs in the data plane; henosis stores nothing.
                "raise_work_order": {
                    "description": "Raise a maintenance work order against this well.",
                    "parameters": {"priority": {"type": "string", "required": True}},
                    "data_source": {"component": "work_order", "output": "work_order_runs"},
                },
            },
        }
    )
    import sqlite3

    con = sqlite3.connect(str(tmp_path / "src.db"))
    con.execute("CREATE TABLE wells (id TEXT, name TEXT)")
    con.execute("INSERT INTO wells VALUES ('moomba-12', 'Moomba 12')")
    con.commit()
    con.close()

    compile_project(project, {"Well": well_et}, store.default_ontology_path(tmp_path))
    return tmp_path


@pytest.fixture
def client(project_dir: Path):
    from fastapi.testclient import TestClient

    # Ordinary read-only served engine — the component dispatch needs no
    # writable source (that is exactly the point of this route).
    with TestClient(create_app(project_dir)) as c:
        yield c


def test_perform_action_dispatches_component(client, registered) -> None:
    resp = client.post(
        "/v1/entities/Well/well:moomba-12/actions/raise_work_order",
        json={"params": {"priority": "high"}},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["subject_id"] == "well:moomba-12"
    assert body["action"] == "raise_work_order"
    assert body["status"] == "completed"
    assert body["run_id"]


def test_missing_required_param_is_400(client, registered) -> None:
    resp = client.post("/v1/entities/Well/well:moomba-12/actions/raise_work_order", json={})
    assert resp.status_code == 400
    assert resp.json()["detail"]["error"] == "ActionParameterError"


def test_unknown_action_is_404(client) -> None:
    resp = client.post("/v1/entities/Well/well:moomba-12/actions/no_such_action", json={})
    assert resp.status_code == 404
    assert resp.json()["detail"]["error"] == "FieldNotFound"


def test_canonical_route_dispatches_with_subject(client, registered) -> None:
    # New name-addressed route: the subject travels in the body, not the URL.
    resp = client.post(
        "/v1/actions/raise_work_order",
        json={"subject": "well:moomba-12", "params": {"priority": "high"}},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["subject_id"] == "well:moomba-12"
    assert body["action"] == "raise_work_order"
    assert body["status"] == "completed"


def test_project_declared_component_dispatches_without_manual_register(tmp_path: Path) -> None:
    """A project that declares its component in henosis.yaml (`components:`)
    dispatches through the route with NO in-test `register_component` — the
    serving app registers it at startup. This is the non-installed-example
    path the Cooper Basin work-order demo relies on so Approve works live."""
    import sqlite3
    import sys

    from fastapi.testclient import TestClient

    from henosis.components.registry import unregister_component

    # A component module on disk, imported by module:Class spec at serve start.
    (tmp_path / "mycomp.py").write_text(
        "from henosis.components import ComponentResult\n"
        "class DeclaredComponent:\n"
        "    def run(self, ctx):\n"
        "        w = ctx.output('work_order_runs')\n"
        "        w.write([{'well': ctx.job.entity_id}])\n"
        "        return ComponentResult(run_id=ctx.job.run_id, status='completed',\n"
        "                               output_store='work_order_runs', rows_written=w.commit())\n"
    )
    project = Project.model_validate(
        {
            "type": "Project",
            "name": "p",
            "version": "0.1.0",
            "connections": {"db": {"type": "sqlite", "path": "src.db"}},
            "components": {"declared_wo": "mycomp:DeclaredComponent"},
        }
    )
    well_et = EntityType.model_validate(
        {
            "type": "EntityType",
            "name": "Well",
            "extends": "PhysicalAsset",
            "identity": {"name": {"type": "string"}},
            "data_source": {
                "connection": "db",
                "table": "wells",
                "id_column": "id",
                "id_prefix": "well:",
                "columns": {"identity.name": "name"},
            },
            "actions": {
                "raise_work_order": {
                    "description": "Raise a maintenance work order against this well.",
                    "parameters": {"priority": {"type": "string", "required": True}},
                    "data_source": {"component": "declared_wo", "output": "work_order_runs"},
                },
            },
        }
    )
    # The manifest on disk is what register_project_components reads.
    import yaml

    (tmp_path / "henosis.yaml").write_text(yaml.safe_dump(project.model_dump(mode="json")))
    con = sqlite3.connect(str(tmp_path / "src.db"))
    con.execute("CREATE TABLE wells (id TEXT, name TEXT)")
    con.execute("INSERT INTO wells VALUES ('moomba-12', 'Moomba 12')")
    con.commit()
    con.close()
    compile_project(project, {"Well": well_et}, store.default_ontology_path(tmp_path))

    try:
        with TestClient(create_app(tmp_path)) as c:
            resp = c.post(
                "/v1/entities/Well/well:moomba-12/actions/raise_work_order",
                json={"params": {"priority": "high"}},
            )
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "completed"
    finally:
        unregister_component("declared_wo")
        sys.path.remove(str(tmp_path.resolve()))
        sys.modules.pop("mycomp", None)
