# Changelog

## 0.3.0

- **Performance page leads with losses**: what was lost, why and where, from a `losses`
  hint on a record type: totals, a trend, a ranking by cause, and the worst assets rolled up
  by a link. With `per`, losses are reported per customer (SAIDI and SAIFI) against targets
  on the roll-up entity.
- **Units from presentation hints**: a project declares its unit systems, conversions,
  large-value steps (e.g. mboe and mmboe) and abbreviations in `presentation.json`
  `units`. The chosen system is remembered per project.
- **`unique` on property details** in `/v1/types`: the canvas uses it to pick each type's
  code (UWI, NMI, work-order number).
- **Examples**: Cooper Basin gains Deferment records with a loss history and opens in US
  oilfield units. The energy distributor's outages are calibrated to SA Power Networks'
  2025/26 reliability figures, with feeder categories, customer counts and targets. Type
  and field descriptions rewritten as plain definitions.
- **Fix**: derived values use their input defaults when an observation file is missing.

## 0.2.2

- **MCP Registry listing** now links the website and source repository and shows the
  henosis logo.

## 0.2.1

- **Ontology page in the canvas** (`/model`, the **Ontology** link in the top bar): your
  sources with live status, a map of every type, and for a selected type each field's
  source column or formula.
- **`GET /v1/sources`**: where each type, field, relationship, time series and document is
  read from (names only, never connection settings or credentials).
- **Location search** in `select` and `aggregate`: `near(entity, 'id', km)`,
  `within(entity, 'area id')` or a bounding box, and `distance_km` to rank by distance.
- **Run with nothing set up**: `henosis serve --example cooper-basin` (and `canvas`) builds
  the bundled example once and reuses it. Without a project, both now explain what to do
  instead of failing with a traceback.
- **MCP Registry listing**: `server.json` and the `mcp-name` marker for
  `io.github.henos-io/henosis`.
- README rewritten, with live demos and a tour; `CONTRIBUTING.md` and issue templates added.

## 0.2.0

- **henosis canvas, bundled.** `henosis canvas` opens the workspace on your project,
  served by the engine with nothing else to install: a map, a network view, 3D sites,
  a maintenance schedule, a performance summary and agent recommendations.
- **Claude Code plugin**: install from the henosis marketplace and run the engine via
  `uvx` with no separate Python install.
- **Read-only mode** (`--read-only`) for public demos: every action is refused and the
  canvas hides its action buttons.
- **Faster selections**: `select` and `aggregate` read observations and relationships
  for a whole page of entities at once, and `limit` now counts matches, not rows scanned.

## 0.1.0

First public release on PyPI as `henosis-engine`: the YAML ontology compiler,
relationship index, REST API (`/v1`), MCP server (`/mcp`), and connectors for AVEVA PI
Web API, PostgreSQL, MySQL, Snowflake, SQLite, REST, Parquet, CSV, ArcGIS and WFS.
