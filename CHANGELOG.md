# Changelog

## Unreleased

- **Location search** in `select` and `aggregate`: `near(entity, 'id', km)`,
  `within(entity, 'area id')` or a bounding box, and `distance_km` to rank by distance.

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
