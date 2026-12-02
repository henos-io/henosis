"""Serves the Canvas SPA at `/` and its presentation hints at `/api/presentation`.

The build in `static/` is copied from henosis-canvas-v2 by `scripts/build-canvas.sh`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

STATIC_DIR = Path(__file__).parent / "static"
_NOT_SPA = ("v1/", "api/", "mcp", "explorer", "health", "docs", "redoc", "openapi.json")


def available() -> bool:
    return (STATIC_DIR / "index.html").is_file()


def _presentation(project_dir: Path) -> dict[str, Any]:
    path = project_dir / "canvas" / "presentation.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise HTTPException(500, f"{path} could not be read: {exc}") from exc
    if not isinstance(data, dict):
        raise HTTPException(500, f"{path} must hold a JSON object")
    return data


def register(app: FastAPI, project_dir: Path) -> None:
    """Call after every other route, so the SPA fallback only sees unmatched paths."""

    @app.get("/api/presentation", include_in_schema=False)
    def _hints() -> JSONResponse:
        return JSONResponse(_presentation(project_dir), headers={"Cache-Control": "no-store"})

    if not available():
        return

    app.mount("/assets", StaticFiles(directory=STATIC_DIR / "assets"), name="canvas-assets")
    root = STATIC_DIR.resolve()
    index = root / "index.html"

    @app.get("/{path:path}", include_in_schema=False)
    def _spa(path: str) -> FileResponse:
        if path.startswith(_NOT_SPA):
            raise HTTPException(404)
        file = (root / path).resolve()
        if path and file.is_relative_to(root) and file.is_file():
            return FileResponse(file)
        return FileResponse(index, headers={"Cache-Control": "no-store"})
