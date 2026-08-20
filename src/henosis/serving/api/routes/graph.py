"""GET /v1/graph — the un-centred "show everything" graph data path for the
Graph and Schematic widgets. Reads the synced `graph_edges` index and returns the
induced subgraph over a node set: one `relationship` (the Schematic's
`kind: network` view) or every relationship (the Graph's neighbourhood),
optionally restricted to a `type` or an explicit `ids` set (the filtered set).
Not nested under an entity — there is no centre.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from henosis.engine.engine import HenosisEngine
from henosis.serving.api.deps import get_engine, unwrap
from henosis.serving.mcp import handlers

router = APIRouter(prefix="/graph", tags=["graph"])


@router.get("")
def network_graph(
    relationship: str | None = None,
    type: str | None = None,
    ids: str | None = None,
    max_nodes: int = 2000,
    engine: HenosisEngine = Depends(get_engine),
) -> dict[str, Any]:
    ids_list = ids.split(",") if ids else None
    return unwrap(
        handlers.network_graph(engine, relationship, type, ids_list, max_nodes)
    )
