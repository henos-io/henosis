"""FastAPI application factory: the REST API (`/v1/...`), the Canvas at `/`
and the explorer SPA, over one `HenosisEngine` opened for the app's lifetime.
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
from fastapi.responses import RedirectResponse
from mcp.server.transport_security import TransportSecuritySettings

from henosis.canvas import router as canvas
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
    mix,
    observations,
    ontology,
    project,
    relationships,
    search,
    select,
    stream,
)
from henosis.serving.mcp.server import MCPServer, create_server
from henosis.streaming import hub_for


class _MCPTransport:
    """ASGI app forwarding to a MCPServer's StreamableHTTP session manager.
    A class instance (not a function) so Starlette's `Route` treats it as a
    raw ASGI app rather than a request/response endpoint — see create_app."""

    def __init__(self, mcp: MCPServer) -> None:
        self._mcp = mcp

    async def __call__(self, scope: object, receive: object, send: object) -> None:
        await self._mcp.session_manager.handle_request(scope, receive, send)  # type: ignore[arg-type]


def _mcp_security() -> TransportSecuritySettings | None:
    """Localhost-only MCP host checks, plus the public hostnames in HENOSIS_PUBLIC_HOSTS."""
    public = [h.strip() for h in os.environ.get("HENOSIS_PUBLIC_HOSTS", "").split(",") if h.strip()]
    if not public:
        return None
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*", *public],
        allowed_origins=[
            "http://127.0.0.1:*",
            "http://localhost:*",
            "http://[::1]:*",
            *(f"https://{h}" for h in public),
        ],
    )


# On stop, requests get this long to finish before open event streams are closed; a stream
# never ends by itself, so without a limit one open map would keep the server running.
SHUTDOWN_GRACE_S = 2


def create_app(project_dir: Path, *, with_mcp: bool = False) -> FastAPI:
    mcp = create_server(project_dir, engine_provider=lambda: app.state.engine) if with_mcp else None
    if mcp is not None:
        mcp.streamable_http_app(transport_security=_mcp_security())

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        register_project_components(project_dir)
        with HenosisEngine(project_dir) as engine:
            app.state.engine = engine
            try:
                if mcp is not None:
                    async with mcp.session_manager.run():
                        yield
                else:
                    yield
            finally:
                hub_for(project_dir).stop()

    app = FastAPI(title="henosis", lifespan=lifespan)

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
    app.include_router(mix.router, prefix="/v1")
    app.include_router(connections.router, prefix="/v1")
    app.include_router(project.router, prefix="/v1")
    app.include_router(stream.router, prefix="/v1")
    app.include_router(health.router)
    register_explorer(app)

    if mcp is not None:
        from starlette.routing import Route

        app.router.routes.append(Route("/mcp", endpoint=_MCPTransport(mcp)))

    if not canvas.available():

        @app.get("/", include_in_schema=False)
        def _root() -> RedirectResponse:
            return RedirectResponse("/explorer")

    canvas.register(app, project_dir)
    return app
