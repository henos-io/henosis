"""Read-only result cache: shared across REST requests, off by default, errors never cached."""

from __future__ import annotations

import pytest

from henosis.serving import result_cache
from henosis.serving.result_cache import ResultCache


@pytest.fixture(autouse=True)
def fresh_cache(monkeypatch):
    monkeypatch.setattr(result_cache, "_cache", None)
    yield
    monkeypatch.setattr(result_cache, "_cache", None)


def _count_calls(client, method: str) -> list[int]:
    engine = client.app.state.engine
    real = getattr(engine, method)
    calls = [0]

    def counted(*args, **kwargs):
        calls[0] += 1
        return real(*args, **kwargs)

    setattr(engine, method, counted)
    return calls


def test_read_only_serves_repeat_requests_from_cache(client, monkeypatch) -> None:
    monkeypatch.setenv("HENOSIS_READ_ONLY", "1")
    calls = _count_calls(client, "get_entity")
    first = client.get("/v1/entities/Well/well:1").json()
    second = client.get("/v1/entities/Well/well:1").json()
    assert first == second
    assert calls[0] == 1
    client.get("/v1/entities/Well/well:2")
    assert calls[0] == 2


def test_off_when_not_read_only(client, monkeypatch) -> None:
    monkeypatch.delenv("HENOSIS_READ_ONLY", raising=False)
    calls = _count_calls(client, "get_entity")
    client.get("/v1/entities/Well/well:1")
    client.get("/v1/entities/Well/well:1")
    assert calls[0] == 2


def test_can_be_turned_off_when_read_only(client, monkeypatch) -> None:
    monkeypatch.setenv("HENOSIS_READ_ONLY", "1")
    monkeypatch.setenv("HENOSIS_RESULT_CACHE", "0")
    calls = _count_calls(client, "get_entity")
    client.get("/v1/entities/Well/well:1")
    client.get("/v1/entities/Well/well:1")
    assert calls[0] == 2


def test_errors_are_not_cached(client, monkeypatch) -> None:
    monkeypatch.setenv("HENOSIS_READ_ONLY", "1")
    calls = _count_calls(client, "get_entity")
    assert client.get("/v1/entities/Well/well:404").status_code == 404
    assert client.get("/v1/entities/Well/well:404").status_code == 404
    assert calls[0] == 2


def test_responses_cannot_change_the_cached_result(client, monkeypatch) -> None:
    monkeypatch.setenv("HENOSIS_READ_ONLY", "1")
    first = client.get("/v1/entities/Well/well:1").json()
    first["identity"]["name"] = "changed"
    assert client.get("/v1/entities/Well/well:1").json()["identity"]["name"] == "Well A"


def test_evicts_least_recent_by_bytes() -> None:
    cache = ResultCache(max_bytes=8_000, ttl_s=60)
    for i in range(40):
        cache.put(f"k{i}".encode(), "x" * 300)
    assert cache.size_bytes <= 8_000
    assert cache.get(b"k0") == (False, None)
    assert cache.get(b"k39")[0] is True


def test_skips_one_oversized_result() -> None:
    cache = ResultCache(max_bytes=8_000, ttl_s=60)
    cache.put(b"big", "x" * 5_000)
    assert cache.get(b"big") == (False, None)


def test_entries_expire(monkeypatch) -> None:
    cache = ResultCache(max_bytes=1_000_000, ttl_s=10)
    now = [100.0]
    monkeypatch.setattr(result_cache.time, "monotonic", lambda: now[0])
    cache.put(b"k", 1)
    assert cache.get(b"k") == (True, 1)
    now[0] = 111.0
    assert cache.get(b"k") == (False, None)
    assert cache.size_bytes == 0
