"""Wires `HenosisEngine` into an MCPServer server. Generic tools mirror the
engine's own method names (see `handlers.py`) rather than one tool per
EntityType: the ontology is user-authored YAML with no fixed type vocabulary,
so a per-type tool surface cannot be generated statically and would need
regenerating, and clients reconnecting, on every recompile. `list_types` and
`get_type` let the calling model discover valid `type` values and field paths.

Covers the query surface (get_entity, list_entities, count_entities,
search_entities, select, aggregate, get_facet_values, get_relationships,
traverse, get_observations, get_latest_observation, get_entity_history,
get_document, list_types, get_type) plus `perform_action`, which dispatches a
declared action to the source system. Excluded: connection introspection
(list_connections, test_connection), network_graph (REST only), and
admin/lifecycle (sync, graph_report).

The engine is opened once for the server's lifetime via MCPServer's lifespan
hook (`ctx.request_context.lifespan_context`), not per call.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import ToolAnnotations

from henosis import __version__
from henosis.engine.engine import HenosisEngine
from henosis.serving.locking import engine_lock
from henosis.serving.mcp import agent, handlers
from henosis.serving.result_cache import CachedEngine

_READ_ONLY = ToolAnnotations(read_only_hint=True)

_Format = Literal["json", "tsv", "md"]

_INSTRUCTIONS = (
    "Live, read-only answers over a henosis model of real assets, read from the source "
    "systems at query time.\n\n"
    "START with list_types: every type with its fields, enum values, observations "
    "(time series) and relationships. Call get_type(name) for units, descriptions and "
    "derived formulas, and whenever two fields look alike — read the descriptions "
    "before choosing which one answers the question.\n\n"
    "NAMES WORK AS IDS everywhere: find(names=['Arlen 012']), traverse('Corvel to Arlen "
    "Trunkline', ...), near(entity,'Arlen Gas Plant',2). An ambiguous name returns the "
    "candidates.\n\n"
    "find is the one query tool: lookups by name, CEL filters, text search, counts "
    "(count_only), and ranked computed columns in ONE call, e.g.\n"
    "  find(\"entity.type=='Well' && entity.operational_status=='constrained'\",\n"
    "       project={'gas':\"latest(entity,'gas_rate')\"}, order_by='gas', descending=true)\n"
    "Fields can be written bare (entity.name). Filter by a related entity by name: "
    "entity.well == 'Corvel 022', or across hops entity.well.field == 'Glass Lake Field'; "
    "entity.<rel> alone is the list of related ids (related(entity,'rel'[,'inbound'])). "
    "Functions: latest(entity,prop) (null when no data), "
    "avg|min|max|sum|count(entity,prop,'30d'), derived(entity,prop), search(entity,text), "
    "near(entity,ref,km), within(entity,ref), distance_km(entity,ref). Results are compact "
    "(id, type, name, projected columns); pass fields=[...] or ['*'] for more.\n\n"
    "aggregate rolls up a set (counts or sum/avg/min/max per group; group_by may be "
    "related(entity,'rel'), groups come back named). traverse follows a network "
    "transitively (direction 'inbound' = upstream); outage=true gives what is cut off. "
    "observations reads time series for one or many entities: mode 'latest' or 'series' "
    "with window '30d' / '1y' / 'all'.\n\n"
    "perform_action is the only tool that changes anything: it routes a declared action "
    "to the source system (some need human approval). Answer concisely: the value or the "
    "names asked for."
)


@dataclass
class AppContext:
    engine: HenosisEngine


@contextmanager
def _locked_engine(ctx: Context) -> Iterator[HenosisEngine]:
    """Yield the session's shared engine while holding `engine_lock`, so an
    MCP tool's DuckDB query serialises against concurrent REST requests over
    the one shared connection in the combined `serve` process (see
    serving/locking.py). Uncontended in stdio/standalone mode."""
    with engine_lock:
        app_context = cast(AppContext, ctx.request_context.lifespan_context)
        yield cast(HenosisEngine, CachedEngine(app_context.engine))


def create_server(
    project_dir: Path,
    engine_provider: Callable[[], HenosisEngine] | None = None,
) -> MCPServer:
    """Build the MCPServer tool server. By default it owns its own engine,
    opened for the server's lifetime (the `serve --stdio` transport).

    Pass `engine_provider` to share a `HenosisEngine` the host process
    already owns — used by the combined `serve` app so REST and MCP query
    one ontology.duckdb session (one ATTACH, no cross-process collision).
    The provider is resolved lazily, per MCP session, so the host can open
    the engine at its own startup and hand it over here."""

    @asynccontextmanager
    async def app_lifespan(server: MCPServer) -> AsyncIterator[AppContext]:
        if engine_provider is not None:
            yield AppContext(engine=engine_provider())
        else:
            with HenosisEngine(project_dir) as engine:
                yield AppContext(engine=engine)

    mcp = MCPServer(
        "henosis",
        instructions=_INSTRUCTIONS,
        version=__version__,
        lifespan=app_lifespan,
    )

    @mcp.tool(annotations=_READ_ONLY)
    def list_types(ctx: Context) -> dict[str, Any]:
        """Every entity type with its description, field names (derived ones end in *),
        enum values, observation (time-series) names, relationships (name -> target
        type) and geometry. Start here."""
        with _locked_engine(ctx) as engine:
            return handlers.list_types_outline(engine)

    @mcp.tool(annotations=_READ_ONLY)
    def get_type(name: str, ctx: Context) -> dict[str, Any]:
        """One type in full: field and observation descriptions, units, enum values,
        derived-metric formulas, documents and relationships. Use it to tell
        look-alike fields apart before answering."""
        with _locked_engine(ctx) as engine:
            return handlers.get_type_compact(engine, name)

    @mcp.tool(annotations=_READ_ONLY)
    def find(
        ctx: Context,
        expression: str | None = None,
        names: list[str] | None = None,
        text: str | None = None,
        types: list[str] | None = None,
        project: dict[str, str] | None = None,
        order_by: str | None = None,
        descending: bool = False,
        limit: int = 50,
        fields: list[str] | None = None,
        count_only: bool = False,
        format: _Format = "json",
    ) -> dict[str, Any]:
        """Find entities: by `names` (or ids), by a CEL `expression`, by free `text`,
        or any combination (ANDed). `project` = {column: cel_expr} adds computed
        columns; `order_by` ranks by a column or expression; `limit` keeps the top N.
        `count_only` returns counts per type instead of rows. Rows are compact (id,
        type, name, projected columns); `fields` adds fields (['*'] for all, derived
        metrics included). `format` tsv|md returns a compact table."""
        with _locked_engine(ctx) as engine:
            return agent.find(
                engine,
                expression,
                names,
                text,
                types,
                project,
                order_by,
                descending,
                limit,
                fields,
                count_only,
                format,
            )

    @mcp.tool(annotations=_READ_ONLY)
    def aggregate(
        expression: str,
        group_by: str,
        ctx: Context,
        metric: str | None = None,
        aggregate: str = "count",
        types: list[str] | None = None,
        format: _Format = "json",
    ) -> dict[str, Any]:
        """Roll up the entities matching `expression` per `group_by` value: a count, or
        sum|avg|min|max of `metric` (a CEL expression, e.g. "latest(entity,'gas_rate')").
        group_by can be a field (entity.operational_status) or a relationship
        (related(entity,'field')); entity groups come back with names."""
        with _locked_engine(ctx) as engine:
            return handlers.aggregate(
                engine, expression, group_by, types, metric, aggregate, 10000, format
            )

    @mcp.tool(annotations=_READ_ONLY)
    def traverse(
        start: str,
        relationship: str,
        ctx: Context,
        direction: str = "outbound",
        max_depth: int = 5,
        outage: bool = False,
        measures: list[str] | None = None,
    ) -> dict[str, Any]:
        """Follow a network relationship (e.g. 'feeds') transitively from `start` (a
        name or id). direction 'outbound' = downstream, 'inbound' = upstream. Nodes
        carry type, name and depth. `outage=true` instead reports what loses its path
        if `start` goes out of service, with `measures` (e.g. ['gas_rate']) summed."""
        with _locked_engine(ctx) as engine:
            return agent.traverse(
                engine, start, relationship, direction, max_depth, outage, measures
            )

    @mcp.tool(annotations=_READ_ONLY)
    def observations(
        entities: list[str],
        property: str,
        ctx: Context,
        mode: str = "latest",
        window: str | None = None,
        from_: str | None = None,
        to: str | None = None,
        resolution: str | None = None,
        aggregation: str = "mean",
    ) -> dict[str, Any]:
        """Time-series values for one or many entities (names or ids). mode 'latest'
        gives each entity's newest value (null when it has none). mode 'series' gives
        points plus min/max/mean over `window` ('30d', '1y', 'all') or `from_`/`to`
        (ISO 8601); `resolution` ('1h', '1d') downsamples with `aggregation`."""
        with _locked_engine(ctx) as engine:
            return agent.observations(
                engine,
                entities,
                property,
                mode,
                window,
                from_,
                to,
                resolution,
                aggregation,
            )

    @mcp.tool(annotations=_READ_ONLY)
    def get_document(entity: str, document: str, ctx: Context) -> dict[str, Any]:
        """One declared document of an entity (name or id): metadata plus a URL or
        base64 content."""
        with _locked_engine(ctx) as engine:
            return agent.get_document(engine, entity, document)

    @mcp.tool(annotations=_READ_ONLY)
    def actions(
        ctx: Context,
        view: str = "list",
        subject_type: str | None = None,
        status: str | None = None,
        subject: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        """view 'list': the declared actions with their parameters (optionally only
        those for `subject_type`). view 'requests': action requests, newest first,
        filtered by `status` (pending|rejected|done|failed) or `subject`."""
        with _locked_engine(ctx) as engine:
            return agent.actions(engine, view, subject_type, status, subject, limit)

    @mcp.tool()
    def perform_action(
        action: str,
        ctx: Context,
        subject: str | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Run a declared action on `subject` (a name or id) with `params`. The only
        tool that changes anything: it routes to the source system, and an action
        declared approval: required returns pending_approval until a person approves."""
        with _locked_engine(ctx) as engine:
            return agent.perform_action(engine, action, subject, params)

    return mcp


def run_server(project_dir: Path) -> None:
    """Serve MCP over stdio (the `serve --stdio` transport). For MCP over
    HTTP, the combined app in serving/api/app.py mounts this same tool
    surface at `/mcp` sharing the REST engine — see `create_app(with_mcp=)`."""
    from henosis.components import register_project_components

    register_project_components(project_dir)
    create_server(project_dir).run(transport="stdio")
