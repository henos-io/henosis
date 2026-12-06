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
from henosis.serving.mcp import handlers
from henosis.serving.result_cache import CachedEngine

_READ_ONLY = ToolAnnotations(read_only_hint=True)

_Format = Literal["json", "tsv", "md"]

_INSTRUCTIONS = (
    "Query interface over a compiled henosis ontology (entities, relationships, "
    "time-series observations, and a network graph).\n\n"
    "DISCOVER FIRST: call list_types() then get_type(name) to learn valid "
    "EntityType names, field paths, observation properties, and relationship "
    "names before other calls. When you need several types, issue their get_type "
    "calls TOGETHER IN ONE TURN (they are independent — the client runs them "
    "concurrently) rather than one after another, so discovery costs one round "
    "trip, not one per type. A wrong name/path doesn't cost a retry: the "
    "not-found error names the closest match and the valid set. Field paths, "
    "enum values, and property names are "
    "EXACTLY what get_type returns — never guess one (e.g. don't assume 'status' "
    "vs 'current_status'); read it. For a property shown `derived: true`, "
    "get_type also returns its `derived_from` ({inputs, expr}) — the observations, "
    "relationships, and formula it is computed from — so a 'what is X derived "
    "from?' question is answered from that one call, not a per-entity probe.\n\n"
    "PREFER ONE SET-CALL OVER A PER-ENTITY LOOP. When a question ranks, "
    "aggregates, or flags a *set* of entities, do NOT fetch each entity then "
    "call get_latest_observation / get_relationships per entity in a loop. "
    "Instead use ONE select(...) with `project` and `order_by`:\n"
    "  select(\"entity.type=='Well' && has_obs(entity,'gas_rate')\",\n"
    "         project={'gas_rate':\"latest(entity,'gas_rate')\",\n"
    "                  'defects':\"size(related(entity,'defects'))\"},\n"
    "         order_by='gas_rate', descending=true, limit=20)\n"
    "returns the ranked wells with their computed columns in a single call. "
    "Functions inside select: latest/avg/min/max/sum/count(entity,prop[,window]), "
    "has_obs(entity,prop), related(entity,rel[,'inbound']), search(entity,text). "
    "related's 'inbound' counts entities pointing AT this one (e.g. "
    "size(related(entity,'subject','inbound')) flags interventions on a well) — "
    "an outbound projection can't reach those. "
    "Location: near(entity,'id',km) or near(entity,lon,lat,km); "
    "within(entity,'area id') (inside a Field/Licence polygon) or "
    "within(entity,west,south,east,north); distance_km(entity,'id'|lon,lat) to rank "
    "by distance — e.g. pipelines within 2 km of a well, nearest first.\n\n"
    "TO ROLL UP A SET, USE aggregate — NOT select-then-tally. For 'how many per "
    "X' or 'average/total/min/max per X' questions, aggregate(expression, "
    "group_by, metric, aggregate) groups the matched set and returns one ranked "
    "row per group in ONE call: aggregate(\"entity.type=='Well'\", "
    "group_by=\"entity.state.status\") counts wells per status; add "
    "metric=\"latest(entity,'gas_rate')\", aggregate='avg' for average gas_rate "
    "per group. Don't fetch every entity and count them yourself.\n\n"
    "TO FOLLOW A NETWORK, USE traverse — NOT repeated get_relationships. "
    "traverse(start_id, relationship, direction) returns every node reachable "
    "over a kind:network relationship in one bounded call; each node carries its "
    "entity_type. direction='outbound' goes downstream; direction='inbound' goes "
    "upstream — e.g. the wells feeding a pipeline: "
    "traverse(pipeline_id,'feeds',direction='inbound') then keep entity_type=='Well'. "
    "(traverse/graph reads are 'as of last henosis sync'; get_relationships is live "
    "but single-hop.)\n\n"
    "get_relationships is for a single hop off one entity; get_entity/"
    "list_entities/count_entities for direct lookups. perform_action dispatches a "
    "declared action to the source system (henosis stores nothing itself).\n\n"
    "BATCH INDEPENDENT CALLS. Reads that don't depend on each other's output — "
    "several get_type or get_entity lookups, a count plus a facet — belong in ONE "
    "turn so they run concurrently; only serialise a call that actually needs a "
    "prior result. Fewer sequential round trips is the single biggest win for how "
    "fast an answer feels.\n\n"
    "ANSWER CONCISELY. Reply with just the answer — the number, the ranked names, "
    "the fact asked for — and stop. Do not restate the question, echo the query or "
    "tool calls you ran, or paste the raw tool result unless the user asks to see "
    "it. If the question wants a single value, answer in a phrase, not a paragraph; "
    "if it wants a ranked list, a short ordered list is enough. Brevity is faster "
    "for the user and cheaper to produce; add explanation only when asked or when a "
    "caveat materially changes the answer."
)

_INSTRUCTIONS_ENV = "HENOSIS_MCP_INSTRUCTIONS"


def instructions_for(variant: str | None) -> str:
    """The MCP instruction block for a variant id (None/"full" → the full block).
    An unknown id falls back to full so a typo never silently changes cost."""
    if variant in (None, "", "full"):
        return _INSTRUCTIONS
    if variant == "trimmed":
        return "\n\n".join(_INSTRUCTIONS.split("\n\n")[:2])
    if variant == "minimal":
        return "Query interface over a compiled henosis ontology."
    return _INSTRUCTIONS


_TOOL_PROFILE_ENV = "HENOSIS_MCP_TOOL_PROFILE"
_LEAN_TOOLS = frozenset(
    {
        "list_types",
        "get_type",
        "select",
        "aggregate",
        "get_entity",
        "list_entities",
        "count_entities",
        "get_relationships",
        "traverse",
        "get_latest_observation",
    }
)


def _tool_in_profile(tool_name: str, profile: str | None) -> bool:
    """Whether `tool_name` is registered under the given profile. Unknown profile
    ids fall back to `full` so a typo never silently drops tools."""
    if profile == "lean":
        return tool_name in _LEAN_TOOLS
    return True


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

    import os

    instructions = instructions_for(os.environ.get(_INSTRUCTIONS_ENV))
    tool_profile = os.environ.get(_TOOL_PROFILE_ENV)
    mcp = MCPServer(
        "henosis", instructions=instructions, version=__version__, lifespan=app_lifespan
    )

    def _profile_tool(*args: Any, **kwargs: Any) -> Callable[[Callable], Callable]:
        """`@mcp.tool` that registers only when the tool is in the active profile
        (see `_tool_in_profile`). A dropped tool's function stays defined but is
        never exposed to the client, shrinking the per-turn schema surface."""

        def deco(fn: Callable) -> Callable:
            if _tool_in_profile(fn.__name__, tool_profile):
                return mcp.tool(*args, **kwargs)(fn)
            return fn

        return deco

    @_profile_tool(annotations=_READ_ONLY)
    def get_entity(
        type: str,
        id: str,
        ctx: Context,
        fields: list[str] | None = None,
        at: str | None = None,
    ) -> dict[str, Any]:
        """Fetch a single entity by EntityType name and ID. `fields` selects
        specific dotted field paths (e.g. "identity.name", "state.*", "*");
        omit for the default identity+state projection. `at` is an ISO 8601
        timestamp for a point-in-time query against a versioned source."""
        with _locked_engine(ctx) as engine:
            return handlers.get_entity(engine, type, id, fields, at)

    @_profile_tool(annotations=_READ_ONLY)
    def list_entities(
        type: str,
        ctx: Context,
        filters: dict[str, Any] | None = None,
        fields: list[str] | None = None,
        at: str | None = None,
        limit: int = 50,
        offset: int = 0,
        format: _Format = "json",
    ) -> dict[str, Any]:
        """List entities of an EntityType. `filters` maps a field path to
        either an exact value or a range object ({"gte"/"lte"/"gt"/"lt": v}).
        The result's `total` is the full matching count, independent of
        `limit`/`offset` — more results may exist than are returned. `format`
        (json|tsv|md, default json) applies to this list result only: tsv/md
        return the rows as a compact table to cut token cost; json is unchanged."""
        with _locked_engine(ctx) as engine:
            return handlers.list_entities(engine, type, filters, fields, at, limit, offset, format)

    @_profile_tool(annotations=_READ_ONLY)
    def search_entities(
        query: str,
        ctx: Context,
        types: list[str] | None = None,
        fields: list[str] | None = None,
        limit: int = 20,
        format: _Format = "json",
    ) -> dict[str, Any]:
        """Find entities by a free-text name/label match — case-insensitive
        substring over every string identity property (name, code, uwi, …),
        across all EntityTypes or a given `types` subset. A finder for locating
        an entity when you know part of its name but not its id, not a ranked
        search engine. Returns entity stubs; call get_entity for full detail.
        `format` (json|tsv|md, default json) applies to this list result only:
        tsv/md return the rows as a compact table to cut token cost."""
        with _locked_engine(ctx) as engine:
            return handlers.search_entities(engine, query, types, fields, limit, format)

    @_profile_tool(annotations=_READ_ONLY)
    def count_entities(
        type: str,
        ctx: Context,
        filters: dict[str, Any] | None = None,
        at: str | None = None,
    ) -> dict[str, Any]:
        """Count entities of an EntityType matching optional filters, without
        fetching them — useful for deciding a fetch/pagination strategy."""
        with _locked_engine(ctx) as engine:
            return handlers.count_entities(engine, type, filters, at)

    @_profile_tool(annotations=_READ_ONLY)
    def select(
        expression: str,
        ctx: Context,
        types: list[str] | None = None,
        limit: int = 200,
        project: dict[str, str] | None = None,
        order_by: str | None = None,
        descending: bool = False,
        format: _Format = "json",
    ) -> dict[str, Any]:
        """Select a subset of entities with a CEL selection expression — the
        composable way to filter across types, attributes, and observation
        thresholds with boolean logic, and (with `project`/`order_by`) return
        ranked computed columns in ONE call instead of a per-entity fan-out.
        Examples:
          entity.type == 'Well' && entity.state.status in ['active','injection']
          entity.type == 'Well' && has_obs(entity,'gas_rate') && latest(entity,'gas_rate') < 50000
          avg(entity,'water_cut','30d') > 80
        Functions: has_obs(entity,prop), latest(entity,prop),
        avg|min|max|sum|count(entity,prop,window), search(entity,text),
        related(entity,rel[,'inbound']) (neighbour-id list; size(...) counts
        them — use 'inbound' to count entities pointing AT this one, e.g.
        size(related(entity,'subject','inbound')) for interventions targeting a
        well), derived(entity,prop) (a derived_from state value, so you can rank
        by a computed metric — order_by="derived(entity,'constraint_ratio')"),
        near(entity,'id',km) | near(entity,lon,lat,km), within(entity,'area id') |
        within(entity,west,south,east,north), distance_km(entity,'id') |
        distance_km(entity,lon,lat) (km, great-circle; rank with order_by).
        Guard any observation/maybe-missing-field predicate (has_obs/has(...)).

        `project` = {column: cel_expr} computes a scalar per matched entity onto
        each result's `computed` (e.g. {"gas_rate":"latest(entity,'gas_rate')",
        "defects":"size(related(entity,'defects'))"}). `order_by` = a projection
        column name or its own cel_expr; `descending` reverses it; `limit` then
        keeps the top N. So "rank the wells feeding pipeline X by current gas
        rate, with defect counts" is a single select, not 3N calls. `types`
        narrows the scan (else inferred from the expression). `format`
        (json|tsv|md, default json) applies to this list result only: tsv/md
        return the rows (including any projected columns) as a compact table."""
        with _locked_engine(ctx) as engine:
            return handlers.select(
                engine, expression, types, limit, project, order_by, descending, format
            )

    @_profile_tool(annotations=_READ_ONLY)
    def aggregate(
        expression: str,
        group_by: str,
        ctx: Context,
        types: list[str] | None = None,
        metric: str | None = None,
        aggregate: str = "count",
        limit: int = 10000,
        format: _Format = "json",
    ) -> dict[str, Any]:
        """Group the entities matching a CEL `expression` by the scalar
        `group_by` expression and return one row per group, ranked by the
        aggregate descending — a bounded roll-up, NOT per-entity fetch-and-tally.
        `aggregate` is 'count' (default) or sum|avg|min|max applied to the
        `metric` CEL expression (required for those). Examples:
          aggregate("entity.type=='Well'", group_by="entity.state.status")
            → count of wells per status
          aggregate("entity.type=='Well' && has_obs(entity,'gas_rate')",
                    group_by="entity.identity.field",
                    metric="latest(entity,'gas_rate')", aggregate='avg')
            → average current gas_rate per field
        Bounded to a context-lookup roll-up: fixed aggregates, no joins, and a
        hard group cap (a high-cardinality group_by errors — group by a
        low-cardinality field or narrow the selection). `format` (json|tsv|md)
        applies to the group rows."""
        with _locked_engine(ctx) as engine:
            return handlers.aggregate(
                engine, expression, group_by, types, metric, aggregate, limit, format
            )

    @_profile_tool(annotations=_READ_ONLY)
    def get_facet_values(
        type: str,
        field: str,
        ctx: Context,
        limit: int = 100,
        format: _Format = "json",
    ) -> dict[str, Any]:
        """Distinct values (with counts, most common first) of one sourced
        field on an EntityType — the candidate values for a filter facet, e.g.
        the operators present or the well statuses in use. `field` is a path
        like 'state.status' or 'identity.operator'. For a filtered query, pass
        the chosen values to list_entities' `filters` as {path: [v1, v2]}.
        `format` (json|tsv|md, default json) applies to this list result only."""
        with _locked_engine(ctx) as engine:
            return handlers.get_facet_values(engine, type, field, limit, format)

    @_profile_tool(annotations=_READ_ONLY)
    def list_types(ctx: Context) -> dict[str, Any]:
        """List every EntityType registered in the project, with its
        description and extends/abstract status."""
        with _locked_engine(ctx) as engine:
            return handlers.list_types(engine)

    @_profile_tool(annotations=_READ_ONLY)
    def get_type(name: str, ctx: Context) -> dict[str, Any]:
        """Return the full compiled schema for one EntityType: its identity/
        state/observation properties, spatial and lifecycle declarations,
        documents, and relationships. `has_data_source` is False for a
        schema-only EntityType populated entirely via hand-authored data —
        get_entity/list_entities/get_relationships have no data to return
        for it even though its schema is fully knowable here."""
        with _locked_engine(ctx) as engine:
            return handlers.get_type(engine, name)

    @_profile_tool(annotations=_READ_ONLY)
    def get_relationships(
        entity_id: str,
        ctx: Context,
        relationship: str | None = None,
        direction: str = "outbound",
        target_type: str | None = None,
        filters: dict[str, Any] | None = None,
        fields: list[str] | None = None,
        format: _Format = "json",
    ) -> dict[str, Any]:
        """Fetch the entities related to `entity_id` through its declared
        relationships. Omit `relationship` to fetch all of them. direction:
        "outbound" (default, live from the source), "inbound" (who points at
        this entity — resolved from the graph index, "as of last sync"; the
        result's `synced_at` reports the freshness bound), or "both". An
        entity's own EntityType is inferred from `entity_id`'s prefix, so no
        separate `type` parameter is needed. `format` (json|tsv|md, default
        json) applies to this list result only: tsv/md return the related
        entities as a compact table."""
        with _locked_engine(ctx) as engine:
            return handlers.get_relationships(
                engine, entity_id, relationship, direction, target_type, filters, fields, format
            )

    @_profile_tool(annotations=_READ_ONLY)
    def traverse(
        entity_id: str,
        relationship: str,
        ctx: Context,
        max_depth: int = 4,
        max_nodes: int = 60,
        direction: str = "outbound",
    ) -> dict[str, Any]:
        """Bounded, directed, cycle-safe trace over one `kind: network`
        relationship — every node and edge reachable from `entity_id` within
        `max_depth` hops in ONE call (nodes carry their `entity_type` and depth;
        the origin is depth 0). Use this to follow a network instead of chaining
        get_relationships hop by hop. `direction="outbound"` goes downstream
        (well → … → plant); `direction="inbound"` goes upstream — e.g. from a
        pipeline back to the wells that feed it: traverse(pipeline_id, 'feeds',
        direction='inbound') then keep the nodes whose entity_type == 'Well'.
        Capped at max_depth=5. Reads the synced graph index (`henosis sync`)."""
        with _locked_engine(ctx) as engine:
            return handlers.traverse(
                engine, entity_id, relationship, max_depth, max_nodes, direction, None
            )

    @_profile_tool(annotations=_READ_ONLY)
    def impact(
        entity_id: str,
        relationship: str,
        ctx: Context,
        measures: list[str] | None = None,
    ) -> dict[str, Any]:
        """What-if outage over one `kind: network` relationship: which nodes lose
        their path if `entity_id` goes out of service. Downstream nodes with no other
        path from a source are cut off; upstream nodes with no other path to a sink
        are stranded; `rerouted` counts the ones still served another way. `totals`
        gives a count per entity_type and, for each property in `measures`, the sum
        of latest values — e.g. impact(compressor_id, 'feeds', measures=['gas_rate'])
        is the gas shut in if that compressor trips. Reads the synced graph index."""
        with _locked_engine(ctx) as engine:
            return handlers.impact(engine, entity_id, relationship, measures)

    @_profile_tool(annotations=_READ_ONLY)
    def get_observations(
        entity_id: str,
        property: str,
        from_: str,
        to: str,
        ctx: Context,
        resolution: str | None = None,
        aggregation: str = "mean",
        format: _Format = "json",
    ) -> dict[str, Any]:
        """Time-series points for one observation property of one entity,
        over the `[from_, to]` ISO-8601 window. Optionally downsample by
        `resolution` (e.g. "1h", "1d") with `aggregation` (mean/min/max/…).
        The entity's EntityType is inferred from `entity_id`'s prefix. `format`
        (json|tsv|md, default json) applies to this point list only: tsv/md
        return the series as a compact table to cut token cost."""
        with _locked_engine(ctx) as engine:
            return handlers.get_observations(
                engine, entity_id, property, from_, to, resolution, aggregation, format
            )

    @_profile_tool(annotations=_READ_ONLY)
    def get_latest_observation(entity_id: str, property: str, ctx: Context) -> dict[str, Any]:
        """The most recent value of one observation property for one entity."""
        with _locked_engine(ctx) as engine:
            return handlers.get_latest_observation(engine, entity_id, property)

    @_profile_tool(annotations=_READ_ONLY)
    def get_entity_history(
        type: str,
        id: str,
        grain: str,
        from_: str,
        to: str,
        ctx: Context,
        fields: list[str] | None = None,
        format: _Format = "json",
    ) -> dict[str, Any]:
        """Calendar-aligned snapshots of one entity's identity/state/spatial
        over `[from_, to]` at `grain` ("daily"|"monthly"|"yearly"). Requires
        an SCD2-versioned primary binding (raises TemporalError otherwise).
        `format` (json|tsv|md, default json) applies to this snapshot list only:
        tsv/md return the snapshots as a compact table."""
        with _locked_engine(ctx) as engine:
            return handlers.get_entity_history(engine, type, id, grain, from_, to, fields, format)

    @_profile_tool(annotations=_READ_ONLY)
    def get_document(
        entity_id: str,
        document: str,
        ctx: Context,
        type: str | None = None,
    ) -> dict[str, Any]:
        """Retrieve one declared document for an entity: its metadata plus
        either a URL (url-shaped bindings) or base64-encoded bytes with a
        decoded byte length (file-shaped bindings)."""
        with _locked_engine(ctx) as engine:
            return handlers.get_document(engine, entity_id, document, type)

    @_profile_tool(annotations=_READ_ONLY)
    def list_actions(
        ctx: Context,
        subject_type: str | None = None,
    ) -> dict[str, Any]:
        """List declared actions and their parameter schema so a caller can
        build a form and pick a valid subject — no action is named in code.
        Each action carries its `subject_target` (the EntityType names its
        subject may be; absent = any type), `subject_required`, and the ordered
        `parameters` (name/type/required/description) the caller must supply.
        Pass `subject_type` to keep only actions runnable on that type (e.g.
        the type of the currently selected entity). The routing target is
        never returned — only what the caller provides."""
        with _locked_engine(ctx) as engine:
            return handlers.list_actions(engine, subject_type)

    @_profile_tool(annotations=_READ_ONLY)
    def perform_action(
        action: str,
        ctx: Context,
        subject: str | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Dispatch a declared action by name and return the outcome. henosis
        stores nothing itself — the action calls a bound statement on the
        source system. `subject` is the entity id the action acts on (its
        EntityType is inferred from the id prefix and checked against the
        action's declared subject.target); omit it for a subject-less global
        action. `params` supply the action's declared inputs. An action
        declared `approval: required` is not run: it returns
        status 'pending_approval' and a request_id, and runs once a person
        approves it (check with list_action_requests)."""
        with _locked_engine(ctx) as engine:
            return handlers.perform_action(engine, action, subject, params, requested_by="agent")

    @_profile_tool(annotations=_READ_ONLY)
    def list_action_requests(
        ctx: Context,
        status: str | None = None,
        subject: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        """Action requests, newest first, with who asked, who decided and the
        outcome. `status`: pending | rejected | done | failed. `subject`
        narrows to one entity id."""
        with _locked_engine(ctx) as engine:
            return handlers.list_action_requests(engine, status, subject, limit)

    return mcp


def run_server(project_dir: Path) -> None:
    """Serve MCP over stdio (the `serve --stdio` transport). For MCP over
    HTTP, the combined app in serving/api/app.py mounts this same tool
    surface at `/mcp` sharing the REST engine — see `create_app(with_mcp=)`."""
    from henosis.components import register_project_components

    register_project_components(project_dir)
    create_server(project_dir).run(transport="stdio")
