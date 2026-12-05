"""Catalogue errors map to HTTP statuses the Canvas can act on."""

from __future__ import annotations

from henosis.serving.api.deps import status_for


def test_no_data_available_is_not_found_not_a_server_error() -> None:
    # A well with no recorded readings must read as "no data" (404), not a 500.
    assert status_for("NoDataAvailable") == 404


def test_connector_faults_stay_bad_gateway() -> None:
    assert status_for("ConnectorError") == 502
