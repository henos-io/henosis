# henosis

**One asset context. Every decision.**

*Open-source asset context platform.*

henosis gives your operation **one shared, live picture of every asset** — one that
your people, your apps, and your AI agents can all use to get answers in seconds and
act on them. Your data never moves; henosis connects the systems you already run and
makes them coherently queryable by humans and AI alike.

It is open-source and self-hosted under MIT.

**[henos.io](https://www.henos.io)** · [Docs](https://www.henos.io/docs) · [Quickstart](https://www.henos.io/docs/quickstart)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="logo/henosis-hero-dark.svg">
  <img alt="One asset context, every decision — people (Canvas), apps (REST API), and AI agents (MCP tools) all draw on one shared, live asset context assembled from existing source systems, with actions flowing back to where the work happens." src="logo/henosis-hero-light.svg">
</picture>

## One opinionated model

henosis's ontology isn't a blank graph of entities and relationships. Across
asset-heavy industries the problems rhyme — and not just for the physical asset.
Whatever you're reasoning about — a well or a pump, but equally a maintenance
schedule, a work order, or an event — a decision about it draws on the same few
things:

- **Identity** — what it is
- **Location** — where it is
- **Observation** — what it's doing, now and over time
- **Documents** — what we know about it
- **Relationships** — what it's connected to

You combine them into a **decision** and close it with an **action** that changes
the asset, feeding the next one. Because henosis builds these in as first-class
roles — not just generic nodes and edges — it *knows* an observation is a
time-series and a location is a place. So it can drive a map, a trend chart, or an
agent's tools straight from your model. A generic ontology can't: it's a blank
canvas you have to build all the meaning on top of.

## Three surfaces, one model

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

- **Universal.** One model, used the same way by a person, an app, or an AI agent —
  through the Canvas, a REST API, or MCP tools. Most tools in this space serve just
  one of the three.
- **Open.** Open-source and self-hosted under MIT — run it yourself, read
  every line, no lock-in. The rest of this lane is closed and expensive.
- **Federated.** Your data stays where it already lives — the historian, the
  maintenance system, the map. henosis resolves it at call time; it never copies or
  moves it. No ETL, no migration.
- **Actionable.** It closes the loop — your people and your agents act on what they
  find, back on the source systems, instead of stopping at read-only answers.

## Works with what you already run

Federation means henosis reads from your systems at call time and never copies or
moves the data. Point it at what you already run:

| | |
|---|---|
| **Historian & signals** | AVEVA PI (OSIsoft) · REST / HTTP APIs |
| **Databases** | PostgreSQL · MySQL · Snowflake · SQLite |
| **Files & lakes** | Parquet · CSV |
| **Geospatial services** | ArcGIS · WFS |
| **Documents** | Document stores |

Not on the list? A connector is a class you register — no fork, no core change.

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
  lives or model everything as nodes and edges — it's a live, queryable, opinionated
  model of your assets that people and agents can act on.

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

## License

[MIT License](LICENSE).
