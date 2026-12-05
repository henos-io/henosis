"""Engine result cache for read-only servers (`henosis serve --read-only`).

A read-only demo's data only changes on redeploy, so engine read results are shared
across requests. Off unless read-only; `HENOSIS_RESULT_CACHE=0` turns it off there too.
"""

from __future__ import annotations

import os
import pickle
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

from henosis.serving.mcp.handlers import read_only

# Pure reads only: no actions, syncs, connection tests, or document bytes.
CACHEABLE = frozenset(
    {
        "get_project",
        "get_entity",
        "list_entities",
        "count_entities",
        "count_by",
        "search_entities",
        "select",
        "aggregate",
        "get_facet_values",
        "list_actions",
        "describe_action",
        "get_entity_history",
        "get_observations",
        "get_latest_observation",
        "get_latest_observations",
        "list_types",
        "get_type",
        "list_connections",
        "get_relationships",
        "get_related_ids",
        "graph_report",
        "traverse",
        "impact",
        "network_graph",
    }
)

_DEFAULT_MAX_MB = 128
_DEFAULT_TTL_S = 3600  # bounds drift for windows the engine resolves from "now"


class ResultCache:
    """LRU by bytes (pickled size), with a time limit per entry. Thread-safe."""

    def __init__(self, max_bytes: int, ttl_s: float) -> None:
        self.max_bytes = max_bytes
        self.ttl_s = ttl_s
        self._items: OrderedDict[bytes, tuple[float, int, Any]] = OrderedDict()
        self._bytes = 0
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def get(self, key: bytes) -> tuple[bool, Any]:
        with self._lock:
            item = self._items.get(key)
            if item is None or item[0] < time.monotonic():
                if item is not None:
                    self._drop(key)
                self.misses += 1
                return False, None
            self._items.move_to_end(key)
            self.hits += 1
            return True, item[2]

    def put(self, key: bytes, value: Any) -> None:
        try:
            size = len(pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL)) + len(key)
        except Exception:
            return
        if size > self.max_bytes // 8:  # one huge result shouldn't flush the rest
            return
        with self._lock:
            if key in self._items:
                self._drop(key)
            self._items[key] = (time.monotonic() + self.ttl_s, size, value)
            self._bytes += size
            while self._bytes > self.max_bytes:
                self._drop(next(iter(self._items)))

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._bytes = 0

    @property
    def size_bytes(self) -> int:
        return self._bytes

    def _drop(self, key: bytes) -> None:
        _, size, _ = self._items.pop(key)
        self._bytes -= size


_cache: ResultCache | None = None
_cache_init = threading.Lock()


def active_cache() -> ResultCache | None:
    """The process's cache when this server is read-only and caching isn't turned off."""
    global _cache
    turned_off = os.environ.get("HENOSIS_RESULT_CACHE", "").lower() in {"0", "false", "no"}
    if not read_only() or turned_off:
        return None
    if _cache is None:
        with _cache_init:
            if _cache is None:
                max_mb = float(os.environ.get("HENOSIS_RESULT_CACHE_MB", _DEFAULT_MAX_MB))
                ttl = float(os.environ.get("HENOSIS_RESULT_CACHE_TTL", _DEFAULT_TTL_S))
                _cache = ResultCache(int(max_mb * 1024 * 1024), ttl)
    return _cache


def cached_call(
    engine: object, name: str, args: tuple, kwargs: dict, compute: Callable[[], Any]
) -> Any:
    """`compute()`, or the cached result of the same engine call. Errors are never cached."""
    cache = active_cache()
    if cache is None or name not in CACHEABLE:
        return compute()
    try:
        key = pickle.dumps((id(engine), name, args, sorted(kwargs.items())))
    except Exception:
        return compute()
    hit, value = cache.get(key)
    if hit:
        return value
    value = compute()
    cache.put(key, value)
    return value


class CachedEngine:
    """Engine proxy that serves cacheable reads from the cache; the caller holds `engine_lock`."""

    def __init__(self, engine: Any) -> None:
        self._engine = engine

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._engine, name)
        if not callable(attr) or name not in CACHEABLE:
            return attr

        def call(*args: Any, **kwargs: Any) -> Any:
            return cached_call(self._engine, name, args, kwargs, lambda: attr(*args, **kwargs))

        return call
