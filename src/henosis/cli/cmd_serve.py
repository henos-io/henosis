"""`henosis serve` — the local serving entry point.

By default it starts the HTTP server: the REST API (`/v1/...`), the Canvas
at `/` and the explorer SPA, over one engine (what `henosis explorer` also does). `--mcp`
additionally mounts the henosis MCP server at `/mcp` (Streamable HTTP) on
the same process and engine, so a Canvas (REST) and Claude Desktop (MCP,
via an `mcp-remote` stdio↔HTTP bridge) are served from one place without
two processes racing on the same `ontology.duckdb`. `--stdio` keeps the
legacy MCP-over-stdio transport for clients that launch a local stdio
child directly. See serving/api/app.py and serving/mcp/server.py.
"""

from __future__ import annotations

import os
from pathlib import Path

import typer
import uvicorn

from henosis.cli.project_source import resolve_project
from henosis.serving.api.app import SHUTDOWN_GRACE_S, create_app
from henosis.serving.mcp.server import run_server


def serve_command(
    project: Path = typer.Option(
        Path("."), "--project", "-p", help="Project directory (containing henosis.yaml)"
    ),
    mcp: bool = typer.Option(
        False, "--mcp", help="Also mount the MCP server at /mcp (Streamable HTTP)"
    ),
    stdio: bool = typer.Option(
        False, "--stdio", help="Serve MCP over stdio only (legacy; no REST/HTTP server)"
    ),
    host: str = typer.Option("127.0.0.1", "--host", help="Bind host (HTTP mode)"),
    port: int = typer.Option(8000, "--port", help="Bind port (HTTP mode)"),
    read_only: bool = typer.Option(
        False, "--read-only", help="Refuse every action (for a public demo); reads still work"
    ),
    example: str | None = typer.Option(
        None,
        "--example",
        help="Serve a bundled example instead, built on first use (e.g. halcyon-basin)",
    ),
) -> None:
    if read_only:
        os.environ["HENOSIS_READ_ONLY"] = "1"
    if stdio and mcp:
        raise typer.BadParameter("--stdio and --mcp are mutually exclusive")
    project = resolve_project(project, example, "serve")
    if stdio:
        typer.echo(f"starting henosis MCP server for {project} (stdio transport)", err=True)
        run_server(project)
        return

    surfaces = "Canvas / + REST /v1 + explorer" + (" + MCP /mcp" if mcp else "")
    typer.echo(f"henosis serve for {project} at http://{host}:{port}  ({surfaces})")
    uvicorn.run(
        create_app(project, with_mcp=mcp),
        host=host,
        port=port,
        timeout_graceful_shutdown=SHUTDOWN_GRACE_S,
    )
