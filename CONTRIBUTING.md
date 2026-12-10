# Contributing to henosis

Thanks for your interest. henosis is an early preview, so the most useful contributions
right now are:

- **Trying it on your own systems** and telling us where it breaks or doesn't fit.
- **Connector requests**: which historian, CMMS, GIS or document store you need.
- **Bug reports** with the steps to reproduce them.
- **Small fixes** to code, docs and examples.

For anything bigger, such as a new connector or a change to the ontology grammar, open an
issue first so we can agree the approach before you write the code.

## Development setup

You need [uv](https://docs.astral.sh/uv/) and Python 3.11+.

```bash
git clone https://github.com/henos-io/henosis.git
cd henosis
uv sync
uv run henosis canvas --example oil-gas   # check it runs
```

## How the code is laid out

A request flows from a surface (CLI, REST, MCP, Canvas) through the engine to the source
systems. The engine never copies source data; it compiles the YAML model into a small
DuckDB catalog and queries the sources live.

| Package | What it does | Start here |
|---|---|---|
| `ontology/` | Loads, validates and compiles the YAML model into `.henosis/ontology.duckdb` | `models.py` (the YAML grammar), `validator.py`, `compiler.py` |
| `engine/` | Answers every read: entities, observations, relationships, derived metrics, selection, actions | `engine.py` (`HenosisEngine`), `planner.py` (SQL per source), `selection.py` (CEL expressions) |
| `connectors/` | Attaches each kind of source (SQLite, Postgres, Snowflake, files, REST, PI) to DuckDB | `registry.py`, then one module per source type |
| `streaming/` | Live readings (MQTT, replay) held in a short in-memory buffer | `hub.py` |
| `graph/` | The synced relationship index behind `traverse` and inbound lookups (`henosis sync`) | `sync.py` |
| `serving/` | The REST API (`api/`, used by Canvas) and the MCP server (`mcp/`, used by agents) | `mcp/agent.py`, `mcp/server.py`, `api/routes/` |
| `components/` | Project components: user code a project registers for actions and derived data | `contract.py` |
| `cli/` | The `henosis` command | `main.py` |
| `scaffold/` | `henosis init`: the bundled examples | `catalog.py` |
| `security/` | Secrets backends for connection credentials | `credentials.py` |

REST and MCP share `serving/mcp/handlers.py`; REST response shapes are pinned by
`contracts/openapi.json`, which Canvas depends on. The examples in `examples/` double as
integration fixtures, and the model grammar is documented at
<https://henos.io/docs/ontology-and-data-sources>.

## Before you open a pull request

CI runs the same checks:

```bash
uv run ruff format --check .
uv run ruff check .
uv run mypy
uv run pytest -q
```

- Add tests for behaviour you change. The integration tests under `tests/integration`
  run against the bundled examples, so prefer those for anything a user would see.
- Keep commits focused, with a short message such as `fix(select): ...` or
  `docs: ...`.
- Keep code comments to a line or two. Put design reasoning in the pull request.

## Questions and security

Open an issue for questions, or email [chris.bouras@henos.io](mailto:chris.bouras@henos.io).
Report vulnerabilities privately as described in [SECURITY.md](SECURITY.md), not in a
public issue.

By contributing, you agree that your contributions are licensed under the
[Apache License 2.0](LICENSE).
