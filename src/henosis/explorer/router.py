"""Serves the explorer SPA's static assets. No handler-calling logic
here — the SPA's own JS calls `/v1/...` directly (same origin).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.responses import Response

_STATIC_DIR = Path(__file__).parent / "static"
_NO_STORE = "no-store, must-revalidate"


class _NoStoreStaticFiles(StaticFiles):
    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = _NO_STORE
        return response


def register(app: FastAPI) -> None:
    app.mount(
        "/explorer/assets",
        _NoStoreStaticFiles(directory=_STATIC_DIR / "assets"),
        name="explorer-assets",
    )

    @app.get("/explorer")
    def _index() -> FileResponse:
        return FileResponse(
            _STATIC_DIR / "index.html", headers={"Cache-Control": _NO_STORE}
        )

    @app.get("/", include_in_schema=False)
    def _root() -> RedirectResponse:
        return RedirectResponse("/explorer")
