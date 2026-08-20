"""REST layer tests for the observations routes added for the Canvas
feature (specs/001-viewer-app) — same fixture/client as test_routes.py,
wrapping `handlers.get_observations`/`get_latest_observation`.
"""

from __future__ import annotations


def test_get_observations(client) -> None:
    resp = client.get(
        "/v1/entities/Well/well:1/observations",
        params={
            "property": "tubing_pressure",
            "from": "2026-06-01T00:00:00",
            "to": "2026-07-02T00:00:00",
        },
    )
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["entity_id"] == "well:1"
    assert payload["property"] == "tubing_pressure"
    assert [p["value"] for p in payload["points"]] == [100.0, 150.0, 200.0]


def test_get_observations_unknown_property_is_404(client) -> None:
    resp = client.get(
        "/v1/entities/Well/well:1/observations",
        params={
            "property": "no_such_property",
            "from": "2026-06-01T00:00:00",
            "to": "2026-07-02T00:00:00",
        },
    )
    assert resp.status_code == 404
    assert resp.json()["detail"]["error"] == "FieldNotFound"


def test_get_observations_malformed_date_is_400(client) -> None:
    resp = client.get(
        "/v1/entities/Well/well:1/observations",
        params={"property": "tubing_pressure", "from": "not-a-date", "to": "2026-07-02T00:00:00"},
    )
    assert resp.status_code == 400
    assert resp.json()["detail"]["error"] == "ValueError"


def test_get_latest_observation(client) -> None:
    resp = client.get(
        "/v1/entities/Well/well:1/observations/latest",
        params={"property": "tubing_pressure"},
    )
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["value"] == 200.0


def test_get_latest_observation_no_data_is_404(client) -> None:
    resp = client.get(
        "/v1/entities/Well/well:2/observations/latest",
        params={"property": "tubing_pressure"},
    )
    assert resp.status_code == 404
    assert resp.json()["detail"]["error"] == "EntityNotFound"
