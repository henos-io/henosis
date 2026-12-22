"""GET /v1/mix — one observation summed across a selection, split by a field."""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

from henosis.engine.engine import HenosisEngine
from henosis.engine.types import HenosisError
from henosis.serving.api.deps import get_engine

router = APIRouter(tags=["observations"])
_CACHE: dict[tuple, tuple[float, dict[str, Any]]] = {}
_TTL_S = 60


@router.get("/mix")
def get_mix(
    expr: str,
    property: str,
    by: str,
    from_: str = Query(alias="from"),
    to: str = Query(default=...),
    resolution: str = "1h",
    split: str | None = None,
    engine: HenosisEngine = Depends(get_engine),
) -> dict[str, Any]:
    key = (expr, property, by, from_, to, resolution, split)
    hit = _CACHE.get(key)
    if hit and time.monotonic() - hit[0] < _TTL_S:
        return hit[1]
    try:
        out = engine.mix(
            expr,
            property,
            by,
            datetime.fromisoformat(from_),
            datetime.fromisoformat(to),
            resolution,
            [s for s in (split or "").split(",") if s],
        )
    except (HenosisError, ValueError) as e:
        raise HTTPException(400, str(e)) from e
    _CACHE[key] = (time.monotonic(), out)
    return out
