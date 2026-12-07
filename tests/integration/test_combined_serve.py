"""Proof that `henosis serve --mcp` — `create_app(with_mcp=True)` — serves
the REST API and the MCP transport from one process over a single shared
engine. This is the combined target design (ARCHITECTURE.md § Local
explorer); the two used to be separate processes, which raced on the same
ontology.duckdb (the `asset_register already exists` ATTACH collision).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from henosis.ontology import store
from henosis.ontology.compiler import compile_project
from henosis.ontology.loader import extract_project_and_entity_types, load_all_documents
from henosis.ontology.validator import validate_documents
from henosis.serving.api.app import create_app

_MCP_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}
_INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "pytest", "version": "0"},
    },
}


@pytest.fixture
def combined_client(halcyon_basin_dir: Path):
    docs = load_all_documents(halcyon_basin_dir)
    result = validate_documents(docs, project_dir=halcyon_basin_dir)
    assert result.ok, [f"{i.path}: {i.message}" for i in result.errors]
    project, entity_types = extract_project_and_entity_types(docs)
    assert project is not None
    compile_project(project, entity_types, store.default_ontology_path(halcyon_basin_dir))
    # MCPServer auto-enables DNS-rebinding protection for localhost binds
    # (allowed_hosts = 127.0.0.1:* / localhost:* / [::1]:*), so the MCP route
    # rejects TestClient's default `testserver` Host with 421. Present an
    # allowed Host — the same shape a real mcp-remote client sends.
    with TestClient(
        create_app(halcyon_basin_dir, with_mcp=True), base_url="http://localhost:8000"
    ) as c:
        yield c


def test_rest_works_in_combined_app(combined_client) -> None:
    resp = combined_client.get("/v1/types")
    assert resp.status_code == 200
    assert "Basin" in {t["name"] for t in resp.json()["types"]}


def test_mcp_transport_mounted_at_slash_mcp(combined_client) -> None:
    # The combined lifespan started the StreamableHTTP session manager off the
    # same engine; a real initialize handshake proves the MCP surface is live
    # in-process alongside REST, mounted at exactly /mcp (no slash redirect).
    resp = combined_client.post("/mcp", json=_INITIALIZE, headers=_MCP_HEADERS)
    assert resp.status_code == 200
    assert resp.headers.get("mcp-session-id")  # stateful session established
    assert '"serverInfo"' in resp.text and "henosis" in resp.text


_PUBLIC = "oil-gas.try.henos.io"


def _compiled(project_dir: Path) -> None:
    docs = load_all_documents(project_dir)
    project, entity_types = extract_project_and_entity_types(docs)
    assert project is not None
    compile_project(project, entity_types, store.default_ontology_path(project_dir))


def test_public_host_rejected_by_default(halcyon_basin_dir: Path, monkeypatch) -> None:
    monkeypatch.delenv("HENOSIS_PUBLIC_HOSTS", raising=False)
    _compiled(halcyon_basin_dir)
    app = create_app(halcyon_basin_dir, with_mcp=True)
    with TestClient(app, base_url=f"https://{_PUBLIC}") as c:
        assert c.post("/mcp", json=_INITIALIZE, headers=_MCP_HEADERS).status_code == 421


def test_public_hosts_allowed_behind_a_proxy(halcyon_basin_dir: Path, monkeypatch) -> None:
    monkeypatch.setenv("HENOSIS_PUBLIC_HOSTS", _PUBLIC)
    _compiled(halcyon_basin_dir)
    app = create_app(halcyon_basin_dir, with_mcp=True)
    with TestClient(app, base_url=f"https://{_PUBLIC}") as c:
        headers = {**_MCP_HEADERS, "Origin": f"https://{_PUBLIC}"}
        assert c.post("/mcp", json=_INITIALIZE, headers=headers).status_code == 200
        other = {**_MCP_HEADERS, "Host": "evil.example"}
        assert c.post("/mcp", json=_INITIALIZE, headers=other).status_code == 421
