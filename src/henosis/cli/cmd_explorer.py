"""`henosis explorer` — starts the local dev explorer: the REST API
(`/v1/...`) plus its static SPA, over HTTP.
"""

from __future__ import annotations

from pathlib import Path

import typer
import uvicorn

from henosis.serving.api.app import SHUTDOWN_GRACE_S, create_app


def explorer_command(
    project: Path = typer.Option(
        Path("."), "--project", "-p", help="Project directory (containing henosis.yaml)"
    ),
    host: str = typer.Option("127.0.0.1", "--host", help="Host to bind"),
    port: int = typer.Option(8000, "--port", help="Port to bind"),
) -> None:
    typer.echo(f"henosis explorer for {project} at http://{host}:{port}/explorer")
    uvicorn.run(
        create_app(project), host=host, port=port, timeout_graceful_shutdown=SHUTDOWN_GRACE_S
    )
