---
name: ontology-workflow
description: Edit a henosis ontology and rebuild it — the edit YAML → validate → compile → sync loop, including releasing the MCP server's lock on the store. Use when changing entity types, relationships, observations, sources, or actions in a henosis project, or when compile/sync reports the store is locked.
---

# Edit and rebuild a henosis ontology

The project's YAML files (`henosis.yaml` and the files it references, usually under
`models/`) are the source of truth. `.henosis/` is generated output; never edit it.
Authoring guide: https://www.henos.io/docs/ontology-and-data-sources

Run the CLI as `uvx henosis-engine@0.2.0 <command>` from the project root.

## Loop

1. Edit the YAML.
2. `uvx henosis-engine@0.2.0 validate` — fix every error before going on.
3. Ask the user to **disconnect** the `henosis` MCP server in `/mcp`. DuckDB allows one
   writer per store, and the running server holds it, so `compile` and `sync` fail with
   `ontology.duckdb is locked by another henosis process` while it is connected.
4. `uvx henosis-engine@0.2.0 compile`, then `uvx henosis-engine@0.2.0 sync`.
5. Ask the user to reconnect `henosis` in `/mcp`, then check the change with
   `list_types` / `get_type`.
6. Point the user at **Ontology** in the canvas (`uvx henosis-engine@0.2.0 canvas`, then
   `/model`) to review the result: the type map, which sources each type reads from, and
   the source column or formula behind every field.

Batch several YAML edits before a rebuild so the user only toggles the server once.
