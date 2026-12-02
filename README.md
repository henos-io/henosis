<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="logo/henosis-mark-dark.svg">
  <img alt="henosis" src="logo/henosis-mark.svg" width="96">
</picture>

# henosis engine 0.1.0

---

**One asset context. Every decision.**<br>
Open-source context engine for physical assets: bring your operational systems into one
live, shared view for people, software and AI agents, without moving your data.

[Website](https://www.henos.io) · [Docs](https://www.henos.io/docs) · [Quickstart](https://www.henos.io/docs/quickstart) · [PyPI](https://pypi.org/project/henosis-engine/)

[![PyPI](https://img.shields.io/pypi/v/henosis-engine?label=pypi&color=0c4a32)](https://pypi.org/project/henosis-engine/)
[![python](https://img.shields.io/badge/python-3.11+-3776ab)](https://www.python.org/)
[![license](https://img.shields.io/badge/license-MIT-574bab)](https://github.com/henos-io/henosis/blob/main/LICENSE)
<br>
[![interfaces](https://img.shields.io/badge/interfaces-REST%20·%20MCP-3ba372)](#connect-an-ai-agent)
[![Claude Code](https://img.shields.io/badge/Claude%20Code-plugin-d97757)](#claude-code-plugin)
[![status](https://img.shields.io/badge/status-early%20preview-orange)](#status)

---

</div>

## What's new in 0.1.0

- **First public release** of the engine on PyPI as `henosis-engine`: YAML ontology
  compiler, relationship index, REST API (`/v1`) and MCP server (`/mcp`).
- **Connectors** for AVEVA PI Web API, PostgreSQL, MySQL, Snowflake, SQLite, REST,
  Parquet, CSV, ArcGIS and WFS.

**Next release**

- **henosis canvas, bundled.** `henosis canvas` opens the workspace on your project,
  served by the engine with nothing else to install. It adds a map, a network view,
  3D sites, a maintenance schedule, a performance summary and agent recommendations.
- **Claude Code plugin**: install from the henosis marketplace and run the engine via
  `uvx` with no separate Python install.
- **Read-only mode** (`--read-only`) for public demos: every action is refused and the
  canvas hides its action buttons.
- **Faster selections**: `select` and `aggregate` read observations and relationships
  for a whole page of entities at once, and `limit` now counts matches, not rows
  scanned.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="logo/henosis-hero-dark.png">
  <img alt="One asset, five roles. A feeder's identity, location, observations, documents and relationships, each read in place from its own source system, then the same context served to the canvas, REST and MCP, and a work order written back to the work-order store." src="logo/henosis-hero-light.png">
</picture>

> **Early and under active development.** henosis is at an early stage and
> changing quickly — expect rough edges, and expect APIs, the ontology grammar
> and the CLI to change between releases. It is not yet recommended for
> production use.
>
> **Available today:** the **henosis engine**, REST API, MCP server, developer
> Explorer and the **henosis canvas** developer preview.

## Built around how asset decisions are made

henosis organises information about your operation into five clear roles:

- **Identity** — what it is
- **Location** — where it is
- **Observation** — what it is doing, now and over time
- **Documents** — what is known about it
- **Relationships** — what it is connected to

These roles give each piece of information a clear purpose. Locations can appear on
maps, observations can be plotted over time, and relationships can be followed
directly. The meaning is built into the model instead of recreated in every tool.

A decision draws on those roles. An action can then write the result back to the
source system, making the new state available to the next decision.

## engine, Explorer and canvas

### engine

The **engine** is the open-source software in this repository. It compiles the YAML
model, resolves data from connected systems and serves the result through:

- **REST API** (`/v1`) for applications and integrations
- **MCP tools** (`/mcp`) for AI agents

Operational values stay in their source systems. The engine stores the compiled
model, routing information and relationship index.

### Explorer

The **Explorer** is a developer interface included with the engine. Use it to inspect
the ontology, test connections, exercise REST endpoints and browse entities while
building a model.

The Explorer is not an operational dashboard and is not **henosis canvas**.

### canvas

**henosis canvas** is the end-user workspace, built from the model's semantic roles so
a new project needs no screens of its own:

- an overview of what needs attention, fleet tables and an entity page for every asset
- a map, the network, and 3D models with defects pinned where they are
- 3D sites that place equipment where it stands, for example a substation's transformers
- trends over any time range, a maintenance schedule and a performance summary
- actions such as raising a work order, and recommendations an agent writes over MCP
  (the Cooper Basin example shows both)

It ships inside the engine package as a developer preview; its source is developed
separately.

## Why henosis

- **One model, multiple interfaces.** Applications use the REST API and AI agents
  call MCP tools. **henosis canvas** brings the same model to people.
- **MIT licensed and self-hosted.** Run henosis in your own environment. Inspect,
  adapt and extend the code.
- **Read data where it lives.** henosis queries historians, maintenance records,
  maps and documents in their source systems. There is no migration or duplicate
  data layer.
- **Write actions back to source systems.** People and agents can act on what they
  find, with governed changes recorded where the work happens.

## Works with what you already run

Connect the systems that already hold your operational context:

| System | Connectors available today |
|---|---|
| Historians and signals | AVEVA PI Web API |
| Databases | PostgreSQL · MySQL · Snowflake · SQLite |
| Services and APIs | REST / HTTP APIs |
| Files and lakes | Parquet · CSV |
| Geospatial services | ArcGIS · WFS |
| Documents | Local file-backed documents |

Need another source? Register a connector without forking or changing the engine
core. Snowflake support uses the optional `snowflake` dependency.

## Where it fits

A generic graph can show what is connected without defining what each connection
means. henosis gives information a clear role and provides tools for querying it,
so applications and agents spend less time working out where to look.

henosis complements an existing data foundation. It does not replace a warehouse,
knowledge graph, digital twin, dashboard or RAG system. It provides a live,
opinionated asset model that those systems can supply or consume.

## Install

henosis requires Python 3.11+. The package name is `henosis-engine`; the CLI command
is `henosis`.

```bash
uv tool install henosis-engine
```

Or install from source:

```bash
git clone https://github.com/henos-io/henosis.git
cd henosis
uv tool install .
```

## Quickstart

Create the included Cooper Basin example and start the local server:

```bash
henosis init cooper-basin
henosis serve -p cooper-basin --mcp
```

Open <http://127.0.0.1:8000> for the **henosis canvas** workspace on the live model:
search across entity types, then follow an asset's relationships, readings, location
and documents. The developer Explorer is at <http://127.0.0.1:8000/explorer>.

The example is a synthetic upstream gas operation backed by local SQLite and
Parquet sources. `henosis init` creates the project, generates its data, compiles
the ontology and builds the relationship index.

Run `henosis init --list` to see the other worked examples. Each scaffolded project
is yours to edit, and its YAML files are the source of truth for the model. See
[Ontology and data sources](https://www.henos.io/docs/ontology-and-data-sources)
for the authoring guide.

## Open canvas

Open the current project in the **henosis canvas** developer preview:

```bash
henosis canvas
```

This starts the engine and opens the workspace in your browser at
`http://127.0.0.1:8000/`. The same server answers REST at `/v1` and MCP at `/mcp`.
`henosis serve` serves the workspace too, without opening a browser.

The workspace works from the schema alone. To tune it, add
`canvas/presentation.json` to the project: navigation, map symbols, the columns a fleet
table ranks by, schedule lanes and performance measures. Both the Cooper Basin and
electricity distributor examples have one.

Add `--read-only` to `henosis canvas` or `henosis serve` to refuse every action, for
example on a public demo.

## Connect an AI agent

Start the server with MCP mounted, then point your client at it through
[`mcp-remote`](https://www.npmjs.com/package/mcp-remote):

```bash
henosis serve -p cooper-basin --mcp
```

```json
{
  "mcpServers": {
    "henosis": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "http://127.0.0.1:8000/mcp", "--http"]
    }
  }
}
```

This works with any MCP client and lets several clients share one running
server. Clients that speak Streamable HTTP natively can point at `/mcp` directly.

Alternatively, a client can launch henosis as a local subprocess over stdio,
which needs no server running and no Node:

```json
{
  "mcpServers": {
    "henosis": {
      "command": "henosis",
      "args": ["serve", "--stdio", "-p", "/absolute/path/to/cooper-basin"]
    }
  }
}
```

Use authentication and HTTPS for any deployment beyond localhost. Remote clients such
as claude.ai custom connectors need a public `https://` address. Behind a reverse proxy,
set `HENOSIS_PUBLIC_HOSTS` to the public hostname (comma-separated for several), or the
MCP endpoint refuses the proxied requests.

### Claude Code plugin

The henosis plugin runs the engine through `uvx`, so the only prerequisite is
[uv](https://docs.astral.sh/uv/getting-started/installation/). From your henosis
project folder:

```bash
claude plugin marketplace add henos-io/henosis
claude plugin install henosis@henosis --scope project
```

Open Claude Code in that folder and the `henosis` MCP server starts against it. Run
`/henosis:setup` to scaffold a worked example or check an existing project.

## Status

henosis is an early technical preview. The engine, compiler, ontology store,
connectors, REST and MCP serving, CLI, developer Explorer and worked examples are
built and exercised against the included scenarios.

APIs may change during the preview. **henosis canvas** is a developer preview and
remains under active development: it is tuned against the included examples, and
making every page work well from the schema alone is the current focus.

## Feedback

If this idea maps to a problem in your environment, open an issue or contact
[Chris Bouras](mailto:chris.bouras@henos.io).

## Security

The engine does not yet include built-in authentication. `serve` binds to
`127.0.0.1` by default. Any deployment reachable beyond localhost needs
authentication and TLS in front of it, or `--read-only` if it should only be read.

To report a vulnerability, see [SECURITY.md](https://github.com/henos-io/henosis/blob/main/SECURITY.md).

## License

[MIT License](https://github.com/henos-io/henosis/blob/main/LICENSE).
