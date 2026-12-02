"""GET /health — trivial liveness check, no engine dependency. Async, so it runs on the
event loop and answers even when every worker thread is queued for the engine. The
richer `/health/sources` (per-connection health) needs
`connection_health()`, not yet implemented.
"""

from __future__ import annotations

from fastapi import APIRouter

from henosis.serving.mcp.handlers import read_only

router = APIRouter(tags=["health"])


@router.get("/health")
async def health() -> dict[str, str | bool]:
    return {"status": "ok", "read_only": read_only()}
