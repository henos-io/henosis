"""GET /v1/select — CEL selection language, a thin
wrapper around `handlers.select`. Cross-type by nature, so top-level like
/v1/search. Query-string shaped: the expression plus an optional repeated
`types` narrowing hint.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

from henosis.engine.engine import HenosisEngine
from henosis.serving.api.deps import get_engine, unwrap
from henosis.serving.mcp import handlers

router = APIRouter(prefix="/select", tags=["select"])


@router.get("")
def select(
    expr: str,
    types: list[str] | None = Query(default=None),
    limit: int = 200,
    project: str | None = Query(
        default=None, description='JSON object {column: cel_expr} of projected columns'
    ),
    order_by: str | None = Query(default=None),
    descending: bool = False,
    engine: HenosisEngine = Depends(get_engine),
) -> dict[str, Any]:
    parsed_project: dict[str, str] | None = None
    if project is not None:
        try:
            parsed_project = json.loads(project)
        except json.JSONDecodeError as ex:
            raise HTTPException(status_code=422, detail=f"`project` must be JSON: {ex}") from ex
        if not isinstance(parsed_project, dict):
            raise HTTPException(status_code=422, detail="`project` must be a JSON object")
    return unwrap(
        handlers.select(engine, expr, types, limit, parsed_project, order_by, descending)
    )
