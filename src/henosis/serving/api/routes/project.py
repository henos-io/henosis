"""GET /v1/project — the identity of the project this engine process is
currently serving (name, version, optional description), read from the
parsed `henosis.yaml` manifest via `HenosisEngine.get_project()`.

It lets a client scope its own state per project. It's a pure read of
already-declared manifest state — no entity or observation data, no new
query capability.

Path note: every other router here mounts under the `/v1` prefix (see
`api/app.py`); this route follows that convention as `/v1/project`. When no
project is loaded or the manifest is unreadable, the loader raises and we
return 503 so the Canvas treats identity as unavailable and falls back to
its default bucket, never blocking.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from henosis.engine.engine import HenosisEngine
from henosis.ontology.loader import LoaderError
from henosis.serving.api.deps import get_engine, unwrap
from henosis.serving.mcp import handlers
from henosis.serving.mcp.handlers import read_only

router = APIRouter(tags=["project"])


@router.get("/project")
def project(engine: HenosisEngine = Depends(get_engine)) -> dict[str, Any]:
    try:
        p = engine.get_project()
    except LoaderError as e:
        raise HTTPException(
            status_code=503, detail={"error": "ProjectUnavailable", "message": str(e)}
        ) from e
    result: dict[str, Any] = {"name": p.name, "version": p.version, "read_only": read_only()}
    if p.description is not None:
        result["description"] = p.description
    return result


@router.get("/sources")
def sources(engine: HenosisEngine = Depends(get_engine)) -> dict[str, Any]:
    """Where each part of the model is read from: connection, table and column names only."""
    return unwrap(handlers.get_sources(engine))
