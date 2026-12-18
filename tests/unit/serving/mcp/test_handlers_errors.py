from __future__ import annotations

import logging

import pytest

from henosis.serving.mcp.handlers import _safe


def test_unexpected_error_is_logged_and_names_its_type(caplog: pytest.LogCaptureFixture) -> None:
    def boom() -> dict[str, object]:
        raise KeyError("missing")

    with caplog.at_level(logging.ERROR, logger="henosis.serving.mcp.handlers"):
        result = _safe(boom)
    assert result == {"error": "InternalError", "message": "KeyError: 'missing'"}
    assert caplog.records and caplog.records[0].exc_info is not None
