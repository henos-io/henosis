"""`henosis canvas`: serve a project with the Canvas workspace and open it in the browser."""

from __future__ import annotations

import os
import threading
import time
import webbrowser
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

import typer
import uvicorn

from henosis.canvas import router as canvas
from henosis.cli.project_source import resolve_project
from henosis.serving.api.app import SHUTDOWN_GRACE_S, create_app


def _open_when_ready(url: str, timeout: float = 60.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urlopen(url + "health", timeout=1):
                webbrowser.open(url)
                return
        except (URLError, OSError):
            time.sleep(0.25)


def canvas_command(
    project: Path = typer.Option(
        Path("."), "--project", "-p", help="Project directory (containing henosis.yaml)"
    ),
    host: str = typer.Option("127.0.0.1", "--host", help="Bind host"),
    port: int = typer.Option(8000, "--port", help="Bind port"),
    read_only: bool = typer.Option(
        False, "--read-only", help="Refuse every action (for a public demo); reads still work"
    ),
    no_open: bool = typer.Option(False, "--no-open", help="Do not open the browser"),
    example: str | None = typer.Option(
        None,
        "--example",
        help="Serve a bundled example instead, built on first use (e.g. halcyon-basin)",
    ),
) -> None:
    """Open the Canvas workspace. The same server also answers REST at /v1 and MCP at /mcp."""
    if not canvas.available():
        typer.secho(
            "This henosis build has no Canvas. Run scripts/build-canvas.sh, or install a release.",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(1)

    project = resolve_project(project, example, "canvas")
    if read_only:
        os.environ["HENOSIS_READ_ONLY"] = "1"
    url = f"http://{host}:{port}/"
    typer.echo(f"henosis Canvas for {project} at {url}  (REST /v1, MCP /mcp)")
    if not no_open:
        threading.Thread(target=_open_when_ready, args=(url,), daemon=True).start()
    uvicorn.run(
        create_app(project, with_mcp=True),
        host=host,
        port=port,
        timeout_graceful_shutdown=SHUTDOWN_GRACE_S,
    )
