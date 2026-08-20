"""Shared FastAPI dependencies: pulling the lifespan-owned `HenosisEngine`
off request state, and the one boundary decision this layer makes
differently from `serving/mcp/handlers.py` — mapping a handler's
`{"error": ...}` dict to a real HTTP status code. MCP always returns 200
with a structured error body (a deliberate transport-level tradeoff, see
handlers.py's docstring); REST is resource-oriented, so real status codes
are the conventional choice here instead of repeating that same tradeoff.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from fastapi import HTTPException, Request

from henosis.engine.engine import HenosisEngine
from henosis.serving.locking import engine_lock

# `HenosisEngine` wraps one DuckDB connection with no internal locking, and
# FastAPI runs sync route handlers in a thread pool. Every request serializes
# through the shared `engine_lock` (serving/locking.py), which the combined
# `serve` process's MCP tools take too.

_STATUS: dict[str, int] = {
    "TypeNotFound": 404,
    "EntityNotFound": 404,
    "FieldNotFound": 404,
    "ConnectionNotFound": 404,
    "DocumentNotFound": 404,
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


def get_engine(request: Request) -> Iterator[HenosisEngine]:
    with engine_lock:
        yield request.app.state.engine


def status_for(error_name: str) -> int:
    """Catalogue error name → HTTP status, for routes that can't return a
    handlers-style dict (e.g. the binary documents route)."""
    return _STATUS.get(error_name, 500)


def unwrap(result: dict[str, Any]) -> dict[str, Any]:
    if "error" in result:
        raise HTTPException(status_code=_STATUS.get(result["error"], 500), detail=result)
    return result
