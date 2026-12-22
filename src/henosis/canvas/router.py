"""Serves the Canvas SPA at `/`, its presentation hints at `/api/presentation`, and the
project's own views (custom visuals in `canvas/views/<name>/`) at `/views/<name>/`.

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
_NOT_SPA = ("v1/", "api/", "views/", "mcp", "explorer", "health", "docs", "redoc", "openapi.json")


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


def _views(project_dir: Path) -> list[dict[str, Any]]:
    """Each `canvas/views/<name>/view.json`: a page Canvas hosts in a frame (postMessage)."""
    root = project_dir / "canvas" / "views"
    out: list[dict[str, Any]] = []
    for d in sorted(root.iterdir()) if root.is_dir() else []:
        manifest = d / "view.json"
        if not manifest.is_file():
            continue
        try:
            m = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        entry = str(m.get("entry", "index.html"))
        if (d / entry).is_file():
            out.append(
                {
                    "name": d.name,
                    "title": m.get("title", d.name),
                    "entry": entry,
                    "contract": str(m.get("contract", "1")),
                    "icon": m.get("icon"),
                }
            )
    return out


def register(app: FastAPI, project_dir: Path) -> None:
    """Call after every other route, so the SPA fallback only sees unmatched paths."""

    @app.get("/api/presentation", include_in_schema=False)
    def _hints() -> JSONResponse:
        return JSONResponse(_presentation(project_dir), headers={"Cache-Control": "no-store"})

    @app.get("/api/views", include_in_schema=False)
    def _view_list() -> JSONResponse:
        return JSONResponse(_views(project_dir), headers={"Cache-Control": "no-store"})

    views = project_dir / "canvas" / "views"
    if views.is_dir():
        app.mount("/views", StaticFiles(directory=views), name="canvas-views")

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
