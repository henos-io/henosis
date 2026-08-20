"""GET/POST /v1/entities/... — thin FastAPI wrappers around
`serving/mcp/handlers.py`'s `get_entity`/`list_entities`, the same
functions the MCP tools call. The split: a plain `GET .../{type}` listing
(limit/offset/fields only) vs. `POST .../{type}/search` for filtered
queries (filters don't fit cleanly in a query string).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from henosis.engine.engine import HenosisEngine
from henosis.serving.api.deps import get_engine, unwrap
from henosis.serving.mcp import handlers

router = APIRouter(prefix="/entities", tags=["entities"])


def _split_fields(fields: str | None) -> list[str] | None:
    return fields.split(",") if fields is not None else None


class SearchBody(BaseModel):
    filters: dict[str, Any] | None = None
    fields: list[str] | None = None
    at: str | None = None
    limit: int = 50
    offset: int = 0


@router.get("/{type}/{id}")
def get_entity(
    type: str,
    id: str,
    fields: str | None = None,
    at: str | None = None,
    engine: HenosisEngine = Depends(get_engine),
) -> dict[str, Any]:
    return unwrap(handlers.get_entity(engine, type, id, _split_fields(fields), at))


@router.get("/{type}")
def list_entities(
    type: str,
    fields: str | None = None,
    limit: int = 50,
    offset: int = 0,
    engine: HenosisEngine = Depends(get_engine),
) -> dict[str, Any]:
    return unwrap(
        handlers.list_entities(engine, type, None, _split_fields(fields), None, limit, offset)
    )


@router.post("/{type}/search")
def search_entities(
    type: str,
    body: SearchBody,
    engine: HenosisEngine = Depends(get_engine),
) -> dict[str, Any]:
    return unwrap(
        handlers.list_entities(
            engine, type, body.filters, body.fields, body.at, body.limit, body.offset
        )
    )


@router.get("/{type}/facets/{field}")
def facet_values(
    type: str,
    field: str,
    limit: int = 100,
    engine: HenosisEngine = Depends(get_engine),
) -> dict[str, Any]:
    """Distinct values (with counts) for a sourced field — populates a filter
    facet's value picker. `field` is a path like `state.status`."""
    return unwrap(handlers.get_facet_values(engine, type, field, limit))
