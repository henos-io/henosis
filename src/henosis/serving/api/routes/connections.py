"""GET /v1/connections, POST /v1/connections/{name}/test — thin wrappers
around `handlers.list_connections`/`handlers.test_connection`.

Introspection/ops endpoints, not exposed as MCP tools. POST (not GET)
for `/test` since it performs a real, non-cached network operation each
call — a declared-but-unreachable connection is a normal `200` result
(`{"ok": false, ...}`), not an HTTP error; only an unknown connection name
raises (404 via `ConnectionNotFound`).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from henosis.engine.engine import HenosisEngine
from henosis.serving.api.deps import get_engine, unwrap
from henosis.serving.mcp import handlers

router = APIRouter(prefix="/connections", tags=["connections"])


@router.get("")
def list_connections(engine: HenosisEngine = Depends(get_engine)) -> dict[str, Any]:
    return unwrap(handlers.list_connections(engine))


@router.post("/{name}/test")
def test_connection(name: str, engine: HenosisEngine = Depends(get_engine)) -> dict[str, Any]:
    return unwrap(handlers.test_connection(engine, name))
