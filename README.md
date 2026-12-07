<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="logo/henosis-mark-dark.svg">
  <img alt="henosis" src="logo/henosis-mark.svg" width="96">
</picture>

# henosis

**One asset context. Every decision.**<br>
Open-source context engine for physical assets. Connect the systems you already run
and give people, apps and AI agents one live view, without moving your data.

**[Try the live demo →](https://oil-gas.try.henos.io)** · [Docs](https://www.henos.io/docs) · [Website](https://www.henos.io)

[![PyPI](https://img.shields.io/pypi/v/henosis-engine?label=pypi&color=0c4a32)](https://pypi.org/project/henosis-engine/)
[![python](https://img.shields.io/badge/python-3.11+-3776ab)](https://www.python.org/)
[![license](https://img.shields.io/badge/license-Apache--2.0-574bab)](https://github.com/henos-io/henosis/blob/main/LICENSE)
[![interfaces](https://img.shields.io/badge/interfaces-REST%20·%20MCP-3ba372)](#connect-an-ai-agent)
[![Claude Code](https://img.shields.io/badge/Claude%20Code-plugin-d97757)](#claude-code-plugin)
[![status](https://img.shields.io/badge/status-early%20preview-orange)](#status)

</div>

<!-- mcp-name: io.github.henos-io/henosis -->

<p align="center">
  <img alt="A tour of henosis canvas, cycling through four views: a map of the Halcyon Basin gathering network with curtailed wells highlighted; the network schematic with the Corvel trunkline over its pressure limit; the Corvel 018 well page with alarms, trends, a 3D wellhead and its location; and a 3D site view of Enfield zone substation with defects pinned on its transformers." src="docs/screenshots/tour.gif" width="800">
</p>

## Live demos

Read-only, no install:

- **[Oil and gas](https://oil-gas.try.henos.io)**: a fictional gas operation, the Halcyon Basin
- **[Electricity distribution](https://electricity.try.henos.io)**: feeders, substations and transformers
- **[Airline fleet](https://aviation.try.henos.io)**: aircraft, flights and crew, with disruption recovery and approvals

Each serves the canvas at `/`, REST at `/v1` and MCP at `/mcp`. All demo data is synthetic:
the operators, assets and readings are fictional and not affiliated with any real company.

## Quickstart

```bash
uv tool install henosis-engine
henosis init halcyon-basin
henosis canvas -p halcyon-basin
```

This builds the Halcyon Basin example (local SQLite and Parquet data) and opens the
canvas at <http://127.0.0.1:8000>. Open **Ontology** to see its sources, types and how
they link. Run `henosis init --list` for the other examples.

Just looking? `henosis canvas --example halcyon-basin` builds the example once into a cache
and opens it, with nothing to set up.

## How it works

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="logo/henosis-architecture-dark.png">
    <img alt="How henosis fits. Your systems (asset register, historian, GIS, documents, work orders) feed the henosis engine, read in place with nothing copied. The engine has three parts: an ontology of typed objects and links, tools that understand place, networks and time, and actions sent back to the systems that own them. The henosis canvas reads from the engine, and engineers, AI agents over MCP and your apps over REST all use it." src="logo/henosis-architecture-light.png" width="800">
  </picture>
</p>

You describe your assets in YAML. Every piece of information takes one of five roles:

| Role | Answers | Drives |
|---|---|---|
| **Identity** | what it is | search, fleet tables |
| **Location** | where it is | maps, 3D sites |
| **Observation** | what it is doing | trends, performance |
| **Documents** | what is known about it | linked records |
| **Relationships** | what it connects to | networks, traversal |

The engine reads each value from its source system when asked and serves the result
through:

- **canvas**: an end-user workspace generated from the roles, with no screens to build
- **REST API** (`/v1`): for applications and integrations
- **MCP** (`/mcp`): for AI agents
- **Explorer** (`/explorer`): for developers building a model

**Actions** such as raising a work order write back to the source system.

## Why henosis

**1. All your sources, not one.** Keep your main data platform and enrich it with live
SCADA and historian readings, GIS, maintenance records and document stores. henosis reads
each one where it lives when asked, so nothing is copied and nothing goes stale.

**2. An opinionated asset model.** Because every piece of information has a role, the
model knows that a pressure is a time series, a well has a position, and a flowline feeds
a compressor. That context is the
basis for a knowledge graph of your operation, without designing one from scratch.

**3. Tools that use that context.** Agents call them over MCP, applications over REST,
and the canvas is built on them. For example:

- **Network traversal**: every well upstream of a compressor, in one call
- **Live filtering and ranking**: pipelines running closest to their pressure limit
- **Location search**: assets within 2 km of a well, or inside a licence area
- **Time series**: any reading on any asset, over any window
- **Documents**: the drawings and reports attached to an asset

**4. Act, not just read.** When you find a problem, raise the work order from the same
place. Actions are declared in the model and written back to the source system, so the
next question sees the new state. An action can require a person's approval first, and
every request and its outcome is logged.

> In the Halcyon Basin demo, an agent finds the Corvel trunkline running at 110% of its
> rated pressure, traces the compressor and three wells behind it, and raises a work order
> on its open defect, all through one model.

## Connectors

| System | Available today |
|---|---|
| Historians | AVEVA PI Web API |
| Databases | PostgreSQL · MySQL · Snowflake · SQLite |
| Files and lakes | Parquet · CSV |
| Geospatial | ArcGIS · WFS |
| Services | REST / HTTP APIs |
| Streams | MQTT · replayed feeds |
| Documents | Local files |

Add your own connector without forking the engine. Snowflake needs the optional
`snowflake` extra.

## Connect an AI agent

To try it with no install, add the live demo as a remote MCP server (for example a
claude.ai custom connector): `https://oil-gas.try.henos.io/mcp`. Then ask:

- *Which pipelines are running closest to their pressure limit?*
- *Which wells feed the Corvel trunkline, and how are they producing?*
- *What's within 2 km of Corvel 018?*

To run it locally with no project, use `henosis serve --stdio --example halcyon-basin`.
For your own project, run the engine over stdio. Your client starts it for you and nothing else needs to be
running:

```json
{
  "mcpServers": {
    "henosis": {
      "command": "henosis",
      "args": ["serve", "--stdio", "-p", "/absolute/path/to/halcyon-basin"]
    }
  }
}
```

To share one server between several clients, run `henosis serve -p halcyon-basin --mcp`
and point them at `http://127.0.0.1:8000/mcp`. Clients that don't speak Streamable HTTP
can connect through [`mcp-remote`](https://www.npmjs.com/package/mcp-remote).

### Claude Code plugin

Requires only [uv](https://docs.astral.sh/uv/getting-started/installation/). From your
project folder:

```bash
claude plugin marketplace add henos-io/henosis
claude plugin install henosis@henosis --scope project
```

Run `/henosis:setup` to scaffold an example or check an existing project.

## Status

henosis is an early preview. The APIs, the ontology grammar and the CLI may change
between releases. The canvas is a developer preview tuned against the included
examples. See [CHANGELOG.md](https://github.com/henos-io/henosis/blob/main/CHANGELOG.md) for what's new.

If henosis matches a problem you have, [open an issue](https://github.com/henos-io/henosis/issues)
or email [Chris Bouras](mailto:chris.bouras@henos.io).

## Security

There is no built-in authentication yet. `serve` binds to `127.0.0.1` by default. Put
authentication and TLS in front of any deployment beyond localhost, or run it with
`--read-only`. Behind a reverse proxy, set `HENOSIS_PUBLIC_HOSTS` to the public
hostname. See [SECURITY.md](https://github.com/henos-io/henosis/blob/main/SECURITY.md) to report a vulnerability.

## License

[Apache 2.0](https://github.com/henos-io/henosis/blob/main/LICENSE)
