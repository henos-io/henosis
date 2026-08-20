"""GET /v1/search — free-text entity finder, a thin wrapper around
`serving/mcp/handlers.py`'s `search_entities` (the same function the MCP
tool calls).

Cross-type by nature, so it's a top-level collection route rather than
nested under `/entities/{type}` — whose own `POST .../{type}/search` is a
*filtered per-type list* (a different operation that happens to share the
"search" word). Query-string shaped: the text plus an optional repeated
`types` filter, no request body.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from henosis.engine.engine import HenosisEngine
from henosis.serving.api.deps import get_engine, unwrap
from henosis.serving.mcp import handlers

router = APIRouter(prefix="/search", tags=["search"])


@router.get("")
def search_entities(
    q: str,
    types: list[str] | None = Query(default=None),
    fields: str | None = None,
    limit: int = 20,
    engine: HenosisEngine = Depends(get_engine),
) -> dict[str, Any]:
    fields_list = fields.split(",") if fields is not None else None
    return unwrap(handlers.search_entities(engine, q, types, fields_list, limit))
