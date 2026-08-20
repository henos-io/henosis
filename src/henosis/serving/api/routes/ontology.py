"""GET /v1/types, GET /v1/types/{name} — thin wrappers around
`handlers.list_types`/`handlers.get_type`.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from henosis.engine.engine import HenosisEngine
from henosis.serving.api.deps import get_engine, unwrap
from henosis.serving.mcp import handlers

router = APIRouter(prefix="/types", tags=["ontology"])


@router.get("")
def list_types(engine: HenosisEngine = Depends(get_engine)) -> dict[str, Any]:
    return unwrap(handlers.list_types(engine))


@router.get("/{name}")
def get_type(name: str, engine: HenosisEngine = Depends(get_engine)) -> dict[str, Any]:
    return unwrap(handlers.get_type(engine, name))
