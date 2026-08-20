"""GET /v1/entities/{type}/{id}/documents/{name} — document retrieval.
File-shaped bindings stream the bytes with
the declared media_type; url-shaped bindings return `{"url": ...}` JSON —
the client decides how to fetch, keeping the engine egress-free.

Not routed through serving/mcp/handlers like the JSON endpoints: the
response body is binary, not a dataclass dict, so the error mapping
happens here with the same catalogue → status table (deps._STATUS).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response

from henosis.engine.engine import HenosisEngine
from henosis.engine.types import HenosisError
from henosis.serving.api.deps import get_engine, status_for

router = APIRouter(prefix="/entities", tags=["documents"])


@router.get("/{type}/{id}/documents/{name}")
def get_document(
    type: str,
    id: str,
    name: str,
    engine: HenosisEngine = Depends(get_engine),
) -> Any:
    try:
        result = engine.get_document(id, name, type=type)
    except (HenosisError, NotImplementedError, ValueError) as e:
        # `type` here is the path parameter, so the builtin is shadowed —
        # use __class__ for the catalogue error name.
        error_name = e.__class__.__name__
        raise HTTPException(
            status_code=status_for(error_name),
            detail={"error": error_name, "message": str(e)},
        ) from e
    if result.url is not None:
        return {"url": result.url}
    return Response(content=result.content, media_type=result.media_type)
