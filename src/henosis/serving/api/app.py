"""FastAPI application factory: the REST API (`/v1/...`) plus the explorer
SPA it serves, over one `HenosisEngine` opened for the app's lifetime.
With `with_mcp=True` the same process also mounts the henosis MCP server
at `/mcp` (Streamable HTTP), sharing that one engine — so REST and MCP
query a single `ontology.duckdb` session (one ATTACH, no second-process
collision). This is the combined `henosis serve` target.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from henosis.components import register_project_components
from henosis.engine.engine import HenosisEngine
from henosis.explorer.router import register as register_explorer
from henosis.serving.api.routes import (
    actions,
    connections,
    documents,
    entities,
    graph,
    health,
    observations,
    ontology,
    project,
    relationships,
    search,
    select,
)
from henosis.serving.mcp.server import MCPServer, create_server


class _MCPTransport:
    """ASGI app forwarding to a MCPServer's StreamableHTTP session manager.
    A class instance (not a function) so Starlette's `Route` treats it as a
    raw ASGI app rather than a request/response endpoint — see create_app."""

    def __init__(self, mcp: MCPServer) -> None:
        self._mcp = mcp

    async def __call__(self, scope: object, receive: object, send: object) -> None:
        await self._mcp.session_manager.handle_request(scope, receive, send)  # type: ignore[arg-type]


def create_app(project_dir: Path, *, with_mcp: bool = False) -> FastAPI:
    # Built first so its lazily-created StreamableHTTP session manager exists
    # before the lifespan references it. The late-bound provider draws the engine
    # from `app.state` at request time.
    mcp = create_server(project_dir, engine_provider=lambda: app.state.engine) if with_mcp else None
    if mcp is not None:
        mcp.streamable_http_app()  # side effect: create the session manager

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Register project-declared logic components so `python`-form actions
        # dispatch in this process. A pip-installed deployment uses entry points.
        register_project_components(project_dir)
        with HenosisEngine(project_dir) as engine:
            app.state.engine = engine
            if mcp is not None:
                # Starlette does not run a mounted sub-app's lifespan, so the
                # MCP session manager is started here, wrapping request serving.
                async with mcp.session_manager.run():
                    yield
            else:
                yield

    app = FastAPI(title="henosis", lifespan=lifespan)

    # A browser-based caller (the Canvas) is a separate origin and needs an
    # explicit CORS allowance; server-side callers are unaffected.
    # `HENOSIS_CORS_ORIGINS` is a comma-separated allowlist, defaulting to the
    # Canvas's local dev origin.
    origins = os.environ.get("HENOSIS_CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[o.strip() for o in origins.split(",") if o.strip()],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(ontology.router, prefix="/v1")
    app.include_router(entities.router, prefix="/v1")
    app.include_router(actions.router, prefix="/v1")
    app.include_router(search.router, prefix="/v1")
    app.include_router(select.router, prefix="/v1")
    app.include_router(relationships.router, prefix="/v1")
    app.include_router(graph.router, prefix="/v1")
    app.include_router(documents.router, prefix="/v1")
    app.include_router(observations.router, prefix="/v1")
    app.include_router(connections.router, prefix="/v1")
    app.include_router(project.router, prefix="/v1")
    app.include_router(health.router)
    register_explorer(app)

    if mcp is not None:
        # Serve the StreamableHTTP transport at exactly `/mcp`. A `Route` holding
        # an ASGI-app *instance* (not a function, which Starlette would wrap as a
        # request/response endpoint) matches the bare path with no trailing-slash
        # redirect, unlike `Mount`. The handler reads the JSON-RPC body, not the
        # URL, so it is path-agnostic.
        from starlette.routing import Route

        app.router.routes.append(Route("/mcp", endpoint=_MCPTransport(mcp)))

    return app
