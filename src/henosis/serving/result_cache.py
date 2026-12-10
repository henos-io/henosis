"""Engine result cache for read-only servers (`henosis serve --read-only`).

A read-only demo's data only changes on redeploy, so engine read results are shared
across requests. Off unless read-only; `HENOSIS_RESULT_CACHE=0` turns it off there too.
An expired entry is still served while one background worker recomputes it, so no
request waits on a cold query once a result has been computed.
"""

from __future__ import annotations

import logging
import os
import pickle
import queue
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

from henosis.serving.locking import engine_lock
from henosis.serving.mcp.handlers import read_only

logger = logging.getLogger(__name__)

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

MISS = object()


class ResultCache:
    """LRU by bytes (pickled size); entries go stale after `ttl_s` but stay until evicted.
    Thread-safe."""

    def __init__(self, max_bytes: int, ttl_s: float) -> None:
        self.max_bytes = max_bytes
        self.ttl_s = ttl_s
        self._items: OrderedDict[bytes, tuple[float, int, Any]] = OrderedDict()
        self._bytes = 0
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def get(self, key: bytes) -> tuple[Any, bool]:
        """(value, stale), or (MISS, False)."""
        with self._lock:
            item = self._items.get(key)
            if item is None:
                self.misses += 1
                return MISS, False
            self._items.move_to_end(key)
            self.hits += 1
            return item[2], item[0] <= time.monotonic()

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


class _Refresher:
    """One daemon worker recomputing stale entries, each key queued at most once."""

    def __init__(self) -> None:
        self._queue: queue.Queue[tuple[ResultCache, bytes, Callable[[], Any]]] = queue.Queue()
        self._pending: set[bytes] = set()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def submit(self, cache: ResultCache, key: bytes, refresh: Callable[[], Any]) -> None:
        with self._lock:
            if key in self._pending:
                return
            self._pending.add(key)
            if self._thread is None:
                self._thread = threading.Thread(
                    target=self._run, name="henosis-cache-refresh", daemon=True
                )
                self._thread.start()
        self._queue.put((cache, key, refresh))

    def _run(self) -> None:
        while True:
            cache, key, refresh = self._queue.get()
            try:
                cache.put(key, refresh())
            except Exception:  # keep serving the stale value
                logger.warning("background refresh failed; serving the cached value", exc_info=True)
            finally:
                with self._lock:
                    self._pending.discard(key)


_refresher = _Refresher()


def cached_call(
    engine: object,
    name: str,
    args: tuple,
    kwargs: dict,
    compute: Callable[[], Any],
    refresh: Callable[[], Any] | None = None,
) -> Any:
    """`compute()`, or the cached result of the same engine call. Errors are never cached.
    `refresh` recomputes a stale entry off-thread, so it must take `engine_lock` itself
    (defaults to `compute`)."""
    cache = active_cache()
    if cache is None or name not in CACHEABLE:
        return compute()
    try:
        key = pickle.dumps((id(engine), name, args, sorted(kwargs.items())))
    except Exception:
        return compute()
    value, stale = cache.get(key)
    if value is not MISS:
        if stale:
            _refresher.submit(cache, key, refresh or compute)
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
            def refresh() -> Any:
                with engine_lock:
                    return attr(*args, **kwargs)

            return cached_call(
                self._engine, name, args, kwargs, lambda: attr(*args, **kwargs), refresh
            )

        return call
