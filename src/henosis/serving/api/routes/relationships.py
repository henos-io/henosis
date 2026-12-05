"""GET /v1/entities/{type}/{id}/relationships — thin wrapper around
`handlers.get_relationships`. `type` is only for REST resource nesting;
the engine infers an entity's type from `id`'s prefix, same as the MCP
tool, so it isn't passed through.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from henosis.engine.engine import HenosisEngine
from henosis.serving.api.deps import get_engine, unwrap
from henosis.serving.mcp import handlers

router = APIRouter(prefix="/entities", tags=["relationships"])


@router.get("/{type}/{id}/relationships")
def get_relationships(
    type: str,
    id: str,
    relationship: str | None = None,
    direction: str = "outbound",
    target_type: str | None = None,
    fields: str | None = None,
    engine: HenosisEngine = Depends(get_engine),
) -> dict[str, Any]:
    fields_list = fields.split(",") if fields is not None else None
    return unwrap(
        handlers.get_relationships(
            engine, id, relationship, direction, target_type, None, fields_list
        )
    )


@router.get("/{type}/{id}/traverse")
def traverse(
    type: str,
    id: str,
    relationship: str,
    direction: str = "outbound",
    max_depth: int = 4,
    max_nodes: int = 60,
    target_type: str | None = None,
    engine: HenosisEngine = Depends(get_engine),
) -> dict[str, Any]:
    """Bounded, directed, cycle-safe network trace over one `kind: network`
    relationship — the Schematic widget's data path. `type` is for REST
    nesting only; the engine infers it from `id`'s prefix."""
    return unwrap(
        handlers.traverse(
            engine, id, relationship, max_depth, max_nodes, direction, None
        )
    )


@router.get("/{type}/{id}/impact")
def impact(
    type: str,
    id: str,
    relationship: str,
    measures: str | None = None,
    max_nodes: int = 500,
    engine: HenosisEngine = Depends(get_engine),
) -> dict[str, Any]:
    """What is cut off if this node goes out of service. `measures` is a
    comma-separated list of observation properties to sum over the affected nodes."""
    measure_list = [m for m in (measures or "").split(",") if m]
    return unwrap(handlers.impact(engine, id, relationship, measure_list, max_nodes))
