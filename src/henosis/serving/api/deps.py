"""Shared FastAPI dependencies: pulling the lifespan-owned `HenosisEngine`
off request state, and the one boundary decision this layer makes
differently from `serving/mcp/handlers.py` — mapping a handler's
`{"error": ...}` dict to a real HTTP status code. MCP always returns 200
with a structured error body (a deliberate transport-level tradeoff, see
handlers.py's docstring); REST is resource-oriented, so real status codes
are the conventional choice here instead of repeating that same tradeoff.
"""

from __future__ import annotations

from typing import Any, cast

from fastapi import HTTPException, Request

from henosis.engine.engine import HenosisEngine
from henosis.serving.locking import engine_lock
from henosis.serving.result_cache import cached_call

_STATUS: dict[str, int] = {
    "ReadOnly": 403,
    "TypeNotFound": 404,
    "EntityNotFound": 404,
    "FieldNotFound": 404,
    "ConnectionNotFound": 404,
    "DocumentNotFound": 404,
    "NoDataAvailable": 404,  # the entity has no recorded readings: not a fault
    "FieldNotSupported": 400,
    "ActionNotSupported": 400,
    "ActionParameterError": 400,
    "TemporalError": 400,
    "TraversalError": 400,
    "SelectionError": 400,
    "ValueError": 400,
    "BadRequest": 400,
    "NotImplementedError": 501,
    "ConnectorError": 502,
    "InternalError": 500,
}


class _LockedEngine:
    """The shared engine with `engine_lock` held around each method call, in the calling thread.

    Holding the lock across a `yield` dependency deadlocks under load: the release runs in
    FastAPI's threadpool, which is full of requests waiting for the same lock."""

    def __init__(self, engine: HenosisEngine) -> None:
        self._engine = engine

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._engine, name)
        if not callable(attr):
            return attr

        def locked(*args: Any, **kwargs: Any) -> Any:
            def call() -> Any:
                with engine_lock:
                    return attr(*args, **kwargs)

            # A cache hit returns without waiting for the lock.
            return cached_call(self._engine, name, args, kwargs, call)

        return locked


def get_engine(request: Request) -> HenosisEngine:
    return cast(HenosisEngine, _LockedEngine(request.app.state.engine))


def status_for(error_name: str) -> int:
    """Catalogue error name → HTTP status, for routes that can't return a
    handlers-style dict (e.g. the binary documents route)."""
    return _STATUS.get(error_name, 500)


def unwrap(result: dict[str, Any]) -> dict[str, Any]:
    if "error" in result:
        raise HTTPException(status_code=_STATUS.get(result["error"], 500), detail=result)
    return result
