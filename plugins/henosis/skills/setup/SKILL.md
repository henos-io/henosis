---
name: setup
description: Set up henosis in the current folder — check uv, scaffold a worked example or verify an existing project, and get the henosis MCP server connected. Use when the user wants to start with henosis, the henosis MCP server is failing to connect, or there is no henosis.yaml yet.
---

# Set up henosis

The plugin's MCP server runs `uvx henosis-engine@0.4.0 serve --stdio -p <project root>`.
It only starts when the folder Claude Code was opened in contains a compiled henosis
project (`henosis.yaml` plus `.henosis/ontology.duckdb`).

Run the engine CLI the same way throughout: `uvx henosis-engine@0.4.0 <command>`.

## Steps

1. **Check uv.** Run `uv --version`. If it is missing, tell the user to install it
   (macOS/Linux: `curl -LsSf https://astral.sh/uv/install.sh | sh`; Windows:
   `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`),
   then restart Claude Code so `uvx` is on its PATH. uv fetches a suitable Python itself.

2. **Warm the cache.** Run `uvx henosis-engine@0.4.0 --version`. The first run downloads
   the engine and can take a minute; afterwards the MCP server starts quickly.

3. **Find or create the project.** Look for `henosis.yaml` in ${CLAUDE_PROJECT_DIR}.
   - **Present:** run `uvx henosis-engine@0.4.0 validate`, then `compile` and `sync` if
     `.henosis/` is missing or stale.
   - **Absent:** run `uvx henosis-engine@0.4.0 init --list`, let the user pick an example
     (`halcyon-basin` is the default walkthrough), and scaffold it into the current folder
     with `uvx henosis-engine@0.4.0 init <example> . --force` only if the folder is empty
     or the user agrees; otherwise scaffold into a new subfolder and tell the user to
     reopen Claude Code there.

4. **Connect.** Ask the user to run `/mcp` and reconnect the `henosis` server (or restart
   Claude Code). Confirm by calling the henosis `list_types` tool.

## Troubleshooting

- `database does not exist`: the project has not been compiled; run `compile` then `sync`.
- `ontology.duckdb is locked by another henosis process`: the MCP server or a
  `henosis serve` holds the store. See the `ontology-workflow` skill.
- Server fails in unrelated repos: the plugin is enabled at user scope. Suggest
  reinstalling with `claude plugin install henosis@henosis --scope project` inside the
  henosis project only.
