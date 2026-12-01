from __future__ import annotations

import json
from pathlib import Path

import pytest

from henosis.canvas import router as canvas

needs_build = pytest.mark.skipif(not canvas.available(), reason="no Canvas build in the package")


def test_presentation_defaults_to_empty(client) -> None:
    resp = client.get("/api/presentation")
    assert resp.status_code == 200
    assert resp.json() == {}


def test_presentation_reads_the_project_file(client, project_dir: Path) -> None:
    (project_dir / "canvas").mkdir()
    (project_dir / "canvas" / "presentation.json").write_text(json.dumps({"nav": ["Well"]}))
    assert client.get("/api/presentation").json() == {"nav": ["Well"]}


def test_presentation_rejects_a_non_object(client, project_dir: Path) -> None:
    (project_dir / "canvas").mkdir()
    (project_dir / "canvas" / "presentation.json").write_text("[1]")
    assert client.get("/api/presentation").status_code == 500


@needs_build
def test_root_serves_the_canvas(client) -> None:
    resp = client.get("/")
    assert resp.status_code == 200
    assert '<div id="root">' in resp.text


@needs_build
@pytest.mark.parametrize("path", ["/t/Well", "/e/Well/W-1", "/map"])
def test_client_routes_fall_back_to_the_canvas(client, path: str) -> None:
    resp = client.get(path)
    assert resp.status_code == 200
    assert '<div id="root">' in resp.text


@needs_build
def test_canvas_files_are_served(client) -> None:
    resp = client.get("/runtime/fonts.css")
    assert resp.status_code == 200
    assert "font-face" in resp.text


@needs_build
@pytest.mark.parametrize("path", ["/v1/nope", "/api/nope", "/mcp/x"])
def test_api_paths_never_fall_back(client, path: str) -> None:
    assert client.get(path).status_code == 404


@needs_build
def test_explorer_and_api_still_win(client) -> None:
    assert "text/html" in client.get("/explorer").headers["content-type"]
    assert client.get("/health").json() == {"status": "ok"}
    assert client.get("/v1/types").status_code == 200
