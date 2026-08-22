# henosis

**One asset context. Every decision.**

*Open-source context engine for physical assets.*

Connect your operational systems into a **live, shared view** that people, software,
and AI agents can query and act on — without moving the source data.

It is open-source and self-hosted under MIT.

**[henos.io](https://www.henos.io)** · [Docs](https://www.henos.io/docs) · [Quickstart](https://www.henos.io/docs/quickstart)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="logo/henosis-hero-dark.svg">
  <img alt="One asset context, every decision — people (Canvas), apps (REST API), and AI agents (MCP tools) all draw on one shared, live asset context assembled from existing source systems, with actions flowing back to where the work happens." src="logo/henosis-hero-light.svg">
</picture>

## Built around how asset decisions are made

Whether you're investigating a well, planning maintenance, or responding to an
event, you need the same five kinds of context:

- **Identity** — what it is
- **Location** — where it is
- **Observation** — what it's doing, now and over time
- **Documents** — what we know about it
- **Relationships** — what it's connected to

You combine them into a **decision** and close it with an **action**: act on the
asset, then carry its new state into the next decision.

henosis defines these roles up front. It knows that a location belongs on a map and
an observation belongs on a timeline, so the same model can power visual tools,
APIs, and agent workflows without rebuilding that meaning for every interface.

## One model, three interfaces

The same compiled model is served three ways, so a person, an application, and an AI
agent all reason over exactly the same context:

- **The Canvas** — a visual workspace for people: maps, trends, entity detail, and
  agent-arrangeable panels.
- **A REST API** (`/v1`) — for applications and systems.
- **MCP tools** (`/mcp`) — for AI agents, exposing the model as typed tools they can
  call.

## Why henosis

Four things set it apart from the platforms it gets compared to — the data
warehouses, the dashboards (semantic layers), and the retrieval tools (RAG):

- **One model, three interfaces.** People work in the Canvas, applications use the
  REST API, and AI agents call MCP tools. Each works from the same definitions and
  context.
- **Open by design.** henosis is MIT-licensed and self-hosted. Run it in your
  environment, inspect the code, and adapt it without being locked into a vendor.
- **Query data in place.** Keep historians, maintenance records, maps, and documents
  in their systems of record. henosis resolves them when needed — no migration or
  duplicate data layer.
- **Move from insight to action.** Use what you find to trigger governed actions in
  the source systems, so a workflow can finish the job instead of stopping at an
  answer.

## Works with what you already run

Connect the systems that already hold your operational context. henosis ships with
connectors for historians, databases, files, geospatial services, APIs, and document
stores.

| | |
|---|---|
| **Historian & signals** | AVEVA PI (OSIsoft) · REST / HTTP APIs |
| **Databases** | PostgreSQL · MySQL · Snowflake · SQLite |
| **Files & lakes** | Parquet · CSV |
| **Geospatial services** | ArcGIS · WFS |
| **Documents** | Document stores |

Need another source? Register a connector without forking or changing the core.

## What it's not

henosis sits *on top of* your data foundation — it doesn't replace the work beneath it.

- **Not a data warehouse — and not a replacement for one.** You still need a data
  foundation: your systems of record, your historian, your prepared data. henosis
  connects and makes sense of what's already there; it doesn't ingest, store, or
  clean your data for you.
- **Not a semantic or metrics layer.** It models your domain — the assets and how
  they relate — for context and action, not metrics and dimensions for BI reporting.
- **Not a dashboard.** The Canvas is a surface onto the model, not the point. The
  value is the shared model underneath, not the charts on top.
- **Not a generic data catalogue or ontology.** It doesn't just document where data
  lives or model everything as nodes and edges — the roles are typed up front, so
  it's a live, queryable model of your assets that people and agents can act on.

Your systems of record stay authoritative; henosis stores schema and routing only,
never your data.

## Install

Requires Python 3.11+. henosis is a CLI tool — install it with
[uv](https://docs.astral.sh/uv/) (or `pipx`):

```bash
uv tool install henosis-engine   # then: henosis --help
# or run without installing:  uvx henosis-engine --help
```

> Published as `henosis-engine` on PyPI; the CLI command is still `henosis`.
> Not yet released — until then, install from source:
> `git clone … && cd henosis && uv sync`, and read `henosis` as
> `uv run henosis` in the commands below.

## Quickstart

A henosis project is a directory containing a `henosis.yaml`. `henosis init`
scaffolds a full worked example and takes it all the way to runnable — no
clone, no data to download:

```bash
henosis init cooper-basin           # scaffold ./cooper-basin, seed, compile, sync
henosis serve -p cooper-basin --mcp # REST API (/v1) + explorer, MCP at /mcp
```

Half a minute later you have a live model: a synthetic upstream gas operation
with 17 entity types, federated over SQLite and Parquet sources.

Then open <http://127.0.0.1:8000> — the **explorer**, a dev UI onto the running
model and the fastest way to see what you just built:

- **Ontology** — every entity type, its properties and what they mean, and a
  graph of how the types relate.
- **Sources** — the systems the model federates, each testable from the page.
- **Query** — every REST endpoint as a form, with the URL it builds.
- **Entity** — search across every type, then walk the model: click a
  relationship to open that entity, see its latest readings, its location on a
  map, and download its documents.

`henosis init --list` shows what else can be scaffolded — `energy-distributor`
is the same engine over an electricity distribution network, deliberately
sharing no vocabulary with the gas model. Each scaffolded project is yours to
edit: the YAML is the whole model.

`init` runs the seed script for you, so there is nothing else to do. These are
the same steps by hand — in a clone, where the examples are already on disk
under `examples/cooper_basin/` (swap the path for `cooper-basin` in a
scaffolded project):

```bash
python examples/cooper_basin/seed_demo.py  # generate the stand-in source systems
henosis compile -p examples/cooper_basin   # validate + compile the YAML into DuckDB
henosis sync -p examples/cooper_basin      # populate the graph from relationship bindings
```

Run them with the server stopped: it holds a write lock on the compiled store.

To author your own model, read the scaffolded project's YAML alongside the
[grammar reference](https://www.henos.io/docs) — it is the whole model.

CLI: `init`, `validate`, `compile`, `sync`, `graph`, `serve`, `explorer`,
`export` (run `henosis --help`).

### Connect an agent (MCP)

Most MCP clients (Claude Desktop, Claude Code, …) speak **stdio**, so they
can't point at an HTTP URL directly. The simplest setup lets the client launch
henosis as a local subprocess — the `--stdio` transport:

```json
{
  "mcpServers": {
    "henosis": {
      "command": "henosis",
      "args": ["serve", "--stdio", "-p", "/abs/path/to/cooper-basin"]
    }
  }
}
```

To share one already-running server instead, run `henosis serve --mcp` (mounts
Streamable HTTP at `/mcp`) and bridge stdio↔HTTP with
[`mcp-remote`](https://www.npmjs.com/package/mcp-remote):

```json
{
  "mcpServers": {
    "henosis": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "http://127.0.0.1:8000/mcp"]
    }
  }
}
```

> **TLS is required beyond localhost.** MCP clients and `mcp-remote` refuse
> plaintext remote transports — any deployment reachable off-box must terminate
> **HTTPS** in front of `/mcp` (e.g. a reverse proxy), or clients won't connect.

## Design & documentation

henosis is split across two repositories:

| Repo | Contents |
|---|---|
| `henosis` (this one) | The engine: compiler, ontology store, connectors, traversal, MCP + REST serving, CLI, dev explorer, worked examples |
| `henosis-canvas` | The Canvas app — Next.js viewing/authoring surface over the REST API |

## Status

Early. The engine, compiler, ontology store, built-in connectors, MCP + REST
serving, CLI, dev explorer, and the Canvas (in `henosis-canvas`) are built and
verified against the worked example; APIs may still change before a tagged
release.

## Security

The engine ships no built-in authentication — `serve` binds to `127.0.0.1`, and
anything reachable beyond localhost needs auth and TLS in front of it. To report
a vulnerability, see [SECURITY.md](SECURITY.md).

## License

[MIT License](LICENSE).
