"""pi_web_api connector — slice 1 (DEMO_SPEC.md §7 PI Historian foundation).

Exercises the connector end to end against the stdlib PI Web API mock
(_pi_server.py): registration, connect/auth, the base-URL health probe, tag →
WebId resolution, recorded-series fetch, latest-value fetch, and the
bad-quality → NULL and unknown-tag error paths. The engine seam that turns a
`tag_template` observation binding into a registered view (so get_observations
reads PI) is slice 2.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from _pi_server import pi_server

from henosis.connectors import rest
from henosis.connectors.fallback_base import ConnectorContext
from henosis.connectors.pi_web_api import PiWebApiConnector
from henosis.engine.types import ConnectorError

_FROM = datetime(2020, 1, 1, tzinfo=UTC)
_TO = datetime.now(UTC) + timedelta(days=1)


def _connect(base: str, **config) -> PiWebApiConnector:
    c = PiWebApiConnector()
    c.connect(ConnectorContext(connection_name="pi", connection={"url": base, **config}))
    return c


def test_pi_web_api_is_registered_as_a_fallback_type() -> None:
    assert "pi_web_api" in rest.FALLBACK_TYPES
    assert rest.get_fallback_connector("pi_web_api") is PiWebApiConnector


def test_connect_requires_a_url() -> None:
    c = PiWebApiConnector()
    with pytest.raises(ConnectorError, match="requires a 'url'"):
        c.connect(ConnectorContext(connection_name="pi", connection={}))


def test_health_check_probes_the_base_url() -> None:
    with pi_server() as (base, _cfg):
        assert _connect(base).health_check() is True


def test_health_check_false_when_unreachable() -> None:
    # Port 1 is unused; the liveness GET raises -> OSError per the probe contract.
    c = _connect("http://127.0.0.1:1/piwebapi", timeout_seconds=0.25)
    with pytest.raises(OSError):
        c.health_check()


def test_resolve_web_id_and_fetch_series() -> None:
    with pi_server(days=7) as (base, _cfg):
        c = _connect(base)
        assert c.resolve_web_id("MOOMBA.WELL_1.GAS_RATE") == "WID_GAS_1"
        batch = c.fetch_series("MOOMBA.WELL_1.GAS_RATE", _FROM, _TO)
        assert batch.num_rows == 7
        assert batch.column_names == ["ts", "value"]
        values = batch.column("value").to_pylist()
        assert all(v is not None for v in values)
        assert values[0] == 400_000.0


def test_unknown_tag_raises() -> None:
    with pi_server() as (base, _cfg):
        c = _connect(base)
        with pytest.raises(ConnectorError, match="No Data Available") as exc_info:
            c.fetch_series("NO.SUCH.TAG", _FROM, _TO)
        # The offending tag is preserved on `cause` for log-side diagnosis.
        assert "NO.SUCH.TAG" in str(exc_info.value.cause)


def test_fetch_latest_and_bad_quality_is_null() -> None:
    with pi_server(latest_good=False) as (base, _cfg):
        c = _connect(base)
        result = c.fetch_latest("MOOMBA.WELL_1.GAS_RATE")
        assert result is not None
        _ts, value = result
        assert value is None  # Good:false -> NULL, not a bogus number


def test_web_id_is_cached() -> None:
    with pi_server() as (base, cfg):
        c = _connect(base)
        c.resolve_web_id("MOOMBA.WELL_1.GAS_RATE")
        first = cfg.request_count
        c.resolve_web_id("MOOMBA.WELL_1.GAS_RATE")  # served from cache — no new request
        assert cfg.request_count == first


def test_resolve_tag_normalises_entity_id() -> None:
    tag = PiWebApiConnector.resolve_tag("well:HX-247", "PLANT.WELL_{entity_id}.GAS_RATE")
    assert tag == "PLANT.WELL_HX_247.GAS_RATE"


def test_fetch_is_rejected_for_entities() -> None:
    from henosis.connectors.fallback_base import FetchRequest

    with pi_server() as (base, _cfg):
        c = _connect(base)
        with pytest.raises(ConnectorError, match="observation"):
            c.fetch(FetchRequest(entity_type="Well"))
