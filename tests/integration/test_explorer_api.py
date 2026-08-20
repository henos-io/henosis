"""End-to-end proof that the REST API works over real HTTP via TestClient —
the REST-layer equivalent of test_mcp_server.py's milestone check ("what wells
are in a field and what's their status"), reachable from a browser.

Runs against the dedicated self-contained `demo` fixture (fixed sqlite data),
not the mutable cooper_basin example. See tests/integration/_demo_project.py.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from _demo_project import MOOMBA_WELL_NAMES, TYPE_NAMES
from fastapi.testclient import TestClient

from henosis.serving.api.app import create_app


@pytest.fixture
def demo_client(demo_dir: Path):
    with TestClient(create_app(demo_dir)) as c:
        yield c


def test_list_types_matches_fixture(demo_client) -> None:
    resp = demo_client.get("/v1/types")
    assert resp.status_code == 200
    assert {t["name"] for t in resp.json()["types"]} == TYPE_NAMES


def test_what_wells_are_in_moomba_field_workflow(demo_client) -> None:
    assert demo_client.get("/v1/types/Field").status_code == 200

    fields_resp = demo_client.get("/v1/entities/Field").json()
    moomba = next(f for f in fields_resp["items"] if f["identity"]["name"] == "Moomba Field")

    wells_resp = demo_client.get("/v1/entities/Well", params={"limit": 100}).json()
    matches = []
    for well in wells_resp["items"]:
        rels = demo_client.get(
            f"/v1/entities/Well/{well['id']}/relationships", params={"relationship": "field"}
        ).json()
        if any(item["target"]["id"] == moomba["id"] for item in rels["items"]):
            matches.append(well)

    assert {w["identity"]["name"] for w in matches} == MOOMBA_WELL_NAMES
    assert all("current_status" in w["identity"] for w in matches)


def test_connections_list_and_test(demo_client) -> None:
    listed = demo_client.get("/v1/connections").json()
    names = {c["name"] for c in listed["connections"]}
    assert names == {"db"}

    resp = demo_client.post("/v1/connections/db/test")
    assert resp.status_code == 200
    assert resp.json()["ok"] is True

    assert demo_client.post("/v1/connections/nonexistent/test").status_code == 404
