"""REST layer tests: same fixture and expectations as
tests/unit/serving/mcp/test_handlers.py / test_server.py (both wrap the
same handlers.py functions), just exercised over HTTP via TestClient
instead of an in-memory MCP session.
"""

from __future__ import annotations


def test_health(client) -> None:
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_list_types(client) -> None:
    resp = client.get("/v1/types")
    assert resp.status_code == 200
    assert {t["name"] for t in resp.json()["types"]} == {"Well", "Field", "Basin"}


def test_get_type_well(client) -> None:
    resp = client.get("/v1/types/Well")
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["has_data_source"] is True
    assert {r["name"] for r in payload["relationships"]} == {"field", "basin"}


def test_get_type_not_found(client) -> None:
    resp = client.get("/v1/types/NoSuchType")
    assert resp.status_code == 404
    assert resp.json()["detail"]["error"] == "TypeNotFound"


def test_get_entity(client) -> None:
    resp = client.get("/v1/entities/Well/well:1")
    assert resp.status_code == 200
    assert resp.json()["identity"]["name"] == "Well A"


def test_get_entity_unknown_type_is_404(client) -> None:
    resp = client.get("/v1/entities/NoSuchType/x:1")
    assert resp.status_code == 404
    assert resp.json()["detail"]["error"] == "TypeNotFound"


def test_list_entities(client) -> None:
    resp = client.get("/v1/entities/Well", params={"limit": 100})
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["total"] == 2
    assert len(payload["items"]) == 2


def test_search_entities_with_filters(client) -> None:
    resp = client.post(
        "/v1/entities/Well/search",
        json={"filters": {"state.status": "active"}},
    )
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["total"] == 1
    assert payload["items"][0]["identity"]["name"] == "Well B"


def test_facet_values_route(client) -> None:
    resp = client.get("/v1/entities/Well/facets/state.status")
    assert resp.status_code == 200
    body = resp.json()
    assert body["type"] == "Well" and body["field"] == "state.status"
    assert {v["value"]: v["count"] for v in body["values"]} == {"shut-in": 1, "active": 1}


def test_in_filter_via_search_route(client) -> None:
    resp = client.post(
        "/v1/entities/Well/search",
        json={"filters": {"state.status": ["active", "shut-in"]}},
    )
    assert resp.status_code == 200
    assert resp.json()["total"] == 2


def test_search_entities_free_text(client) -> None:
    # Cross-type free-text finder (distinct from the per-type filtered
    # POST .../{type}/search above).
    resp = client.get("/v1/search", params={"q": "Well A"})
    assert resp.status_code == 200
    payload = resp.json()
    assert {i["id"] for i in payload["items"]} == {"well:1"}


def test_search_entities_types_filter(client) -> None:
    resp = client.get("/v1/search", params={"q": "Well", "types": ["Well"]})
    assert resp.status_code == 200
    assert {i["id"] for i in resp.json()["items"]} == {"well:1", "well:2"}


def test_search_entities_unknown_type_is_404(client) -> None:
    resp = client.get("/v1/search", params={"q": "x", "types": ["NoSuchType"]})
    assert resp.status_code == 404
    assert resp.json()["detail"]["error"] == "TypeNotFound"


def test_select_route(client) -> None:
    resp = client.get(
        "/v1/select", params={"expr": "entity.type == 'Well' && entity.state.status == 'active'"}
    )
    assert resp.status_code == 200
    assert {i["id"] for i in resp.json()["items"]} == {"well:2"}


def test_select_limit_bounds_matches_not_the_scan(client) -> None:
    # An id predicate runs per entity, so the limit applies after it, not to rows scanned.
    resp = client.get(
        "/v1/select", params={"expr": "entity.id == 'well:2'", "types": ["Well"], "limit": 1}
    )
    assert resp.status_code == 200
    assert [i["id"] for i in resp.json()["items"]] == ["well:2"]


def test_select_invalid_expression_is_400(client) -> None:
    resp = client.get("/v1/select", params={"expr": "this is not (((valid"})
    assert resp.status_code == 400
    assert resp.json()["detail"]["error"] == "SelectionError"


def test_get_relationships(client) -> None:
    resp = client.get("/v1/entities/Well/well:1/relationships", params={"relationship": "field"})
    assert resp.status_code == 200
    payload = resp.json()
    assert len(payload["items"]) == 1
    assert payload["items"][0]["target"]["id"] == "field:1"


def test_get_document_streams_bytes_with_media_type(client) -> None:
    resp = client.get("/v1/entities/Well/well:1/documents/manual")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/pdf")
    assert resp.content == b"%PDF-manual-for-well-1"


def test_get_document_unbound_is_field_not_supported(client) -> None:
    resp = client.get("/v1/entities/Well/well:1/documents/log_suite")
    assert resp.status_code == 400
    assert resp.json()["detail"]["error"] == "FieldNotSupported"


def test_get_document_missing_file_is_document_not_found(client) -> None:
    resp = client.get("/v1/entities/Well/well:2/documents/manual")
    assert resp.status_code == 404
    assert resp.json()["detail"]["error"] == "DocumentNotFound"


def test_get_relationships_inbound_unsynced_is_empty(client) -> None:
    # Inbound is graph-backed; on an unsynced project it resolves to empty
    # (200), not a 501 — the freshness bound is null.
    resp = client.get("/v1/entities/Well/well:1/relationships", params={"direction": "inbound"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["items"] == [] and body["synced_at"] is None


def test_list_connections(client) -> None:
    resp = client.get("/v1/connections")
    assert resp.status_code == 200
    assert resp.json()["connections"] == [
        {"name": "db", "connection_type": "sqlite"},
        {"name": "docs", "connection_type": "file"},
    ]


def test_test_connection_ok(client) -> None:
    resp = client.post("/v1/connections/db/test")
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["ok"] is True
    assert payload["connection_type"] == "sqlite"


def test_test_connection_unknown_name_is_404(client) -> None:
    resp = client.post("/v1/connections/nonexistent/test")
    assert resp.status_code == 404
    assert resp.json()["detail"]["error"] == "ConnectionNotFound"


def test_explorer_index_served(client) -> None:
    resp = client.get("/explorer")
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]


def test_explorer_static_asset_served(client) -> None:
    resp = client.get("/explorer/assets/main.js")
    assert resp.status_code == 200


# --- traverse endpoint (004 T018) ---------------------------------------------


def test_traverse_endpoint(project_dir) -> None:
    from fastapi.testclient import TestClient

    from henosis.engine.engine import HenosisEngine
    from henosis.serving.api.app import create_app

    # sync writes the graph edges (writable), then the read-only client reads them.
    with HenosisEngine(project_dir, read_only=False) as eng:
        eng.sync()

    with TestClient(create_app(project_dir)) as c:
        resp = c.get("/v1/entities/Well/well:1/traverse", params={"relationship": "field"})
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["origin"] == "well:1"
        depths = {n["id"]: n["depth"] for n in payload["nodes"]}
        assert depths["well:1"] == 0 and depths["field:1"] == 1
        assert {(e["from_id"], e["to_id"]) for e in payload["edges"]} == {("well:1", "field:1")}
        assert payload["truncated"] is None
        assert payload["last_synced_at"] is not None

        # Error mapping.
        assert (
            c.get("/v1/entities/Well/well:1/traverse", params={"relationship": "nope"}).status_code
            == 404
        )
        assert (
            c.get(
                "/v1/entities/Well/well:1/traverse",
                params={"relationship": "field", "max_depth": 51},
            ).status_code
            == 400
        )
        # Inbound walks the edge index backward: from field:1 back to the wells
        # that point at it via `field` (the "upstream entities feeding X" query,
        # e.g. the wells feeding a pipeline).
        inbound = c.get(
            "/v1/entities/Field/field:1/traverse",
            params={"relationship": "field", "direction": "inbound"},
        )
        assert inbound.status_code == 200
        idepths = {n["id"]: n["depth"] for n in inbound.json()["nodes"]}
        assert idepths["field:1"] == 0 and idepths["well:1"] == 1


# --- graph endpoint (un-centred show-all — SELECTION_LANGUAGE.md follow-up) ----


def test_graph_endpoint(project_dir) -> None:
    from fastapi.testclient import TestClient

    from henosis.engine.engine import HenosisEngine
    from henosis.serving.api.app import create_app

    with HenosisEngine(project_dir, read_only=False) as eng:
        eng.sync()

    with TestClient(create_app(project_dir)) as c:
        # Every edge of one relationship, un-centred. well:1 → field:1 is the
        # only `field` edge (well:2 has a NULL field_id).
        resp = c.get("/v1/graph", params={"relationship": "field"})
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["relationship"] == "field"
        assert {(e["from_id"], e["to_id"]) for e in payload["edges"]} == {("well:1", "field:1")}
        assert {n["id"] for n in payload["nodes"]} >= {"well:1", "field:1"}
        assert payload["last_synced_at"] is not None

        # Induced over a filtered id set — with only well:1 kept, the edge onto
        # field:1 drops (both endpoints must survive).
        induced = c.get("/v1/graph", params={"relationship": "field", "ids": "well:1"}).json()
        assert induced["edges"] == []
        assert {n["id"] for n in induced["nodes"]} == {"well:1"}

        # Bad relationship for a given type → 404.
        assert (
            c.get("/v1/graph", params={"relationship": "nope", "type": "Well"}).status_code == 404
        )


def test_read_only_refuses_actions_and_says_so(client, monkeypatch) -> None:
    monkeypatch.setenv("HENOSIS_READ_ONLY", "1")
    resp = client.post("/v1/actions/anything", json={"subject": "well:1", "params": {}})
    assert resp.status_code == 403
    assert resp.json()["detail"]["error"] == "ReadOnly"
    assert client.get("/health").json()["read_only"] is True


def test_project_is_writable_by_default(client, monkeypatch) -> None:
    monkeypatch.delenv("HENOSIS_READ_ONLY", raising=False)
    assert client.get("/health").json()["read_only"] is False


def test_health_runs_on_the_event_loop() -> None:
    # A sync route queues behind busy worker threads, so the host's health check fails under load.
    import inspect

    from henosis.serving.api.routes.health import health

    assert inspect.iscoroutinefunction(health)
