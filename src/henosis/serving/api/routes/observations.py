"""GET /v1/entities/{type}/{id}/observations[/latest] — thin wrappers
around `handlers.get_observations`/`handlers.get_latest_observation`.
`type` is only for REST resource nesting; the engine infers an entity's
type from `id`'s prefix, same as `relationships.py`'s route.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from henosis.engine.engine import HenosisEngine
from henosis.serving.api.deps import get_engine, unwrap
from henosis.serving.mcp import handlers

router = APIRouter(prefix="/entities", tags=["observations"])


@router.get("/{type}/{id}/observations")
def get_observations(
    type: str,
    id: str,
    property: str,
    from_: str = Query(alias="from"),
    to: str = Query(default=...),
    resolution: str | None = None,
    aggregation: str = "mean",
    engine: HenosisEngine = Depends(get_engine),
) -> dict[str, Any]:
    return unwrap(
        handlers.get_observations(engine, id, property, from_, to, resolution, aggregation)
    )


@router.get("/{type}/{id}/observations/latest")
def get_latest_observation(
    type: str,
    id: str,
    property: str,
    engine: HenosisEngine = Depends(get_engine),
) -> dict[str, Any]:
    return unwrap(handlers.get_latest_observation(engine, id, property))
