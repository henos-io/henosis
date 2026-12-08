# Oil and gas — upstream gas production

A synthetic gas field you can interrogate: wells flowing through gathering
pipelines into a processing plant, with defects, work orders and a maintenance
schedule on top.

> **Fictional data.** Halcyon Basin, its operator (Example Gas Co), fields,
> wells, pipelines, plant and every reading, defect and work order are invented
> for demonstration. They do not describe, and are not affiliated with, any real
> operator or asset. The network layout is adapted from public datasets
> (Geoscience Australia 'Oil and Gas Infrastructure', CC BY 4.0, and the South
> Australian PEPS well register), then mirrored and moved to northern NSW, so
> it looks plausible without matching any real field.

It exists to show the point of henosis — the asset register, the historian and
the maintenance system stay where they are, and you ask questions **across**
them. Nothing here is copied into henosis; it reads from a SQLite registry, a
folder of Parquet telemetry and a document store at query time.

If you are new to henosis, start here, then look at
`../energy_distributor/` for the same machinery in a different industry.

## Run it

Needs henosis installed (`uv sync` or `pip install -e .` from the repo root).

```bash
python seed_demo.py          # build the source systems, compile, run actions, index the graph
henosis canvas               # canvas, REST and MCP on http://127.0.0.1:8000
henosis serve --mcp          # the same, without opening a browser
```

`seed_demo.py` takes ~25s and is safe to re-run — it rebuilds everything from
scratch. With `serve --mcp` running, point an agent at
`http://127.0.0.1:8000/mcp` and ask the questions below in plain English.

## What you can ask it

There is one story running end to end: **a pipeline is constrained, so wells
behind it are shut in, so that becomes work.** Each step is a real call — the
outputs below are from an actual run.

**"Which gathering segments are running over capacity?"**

```python
select("entity.type == 'Pipeline'",
       project={"ratio": "derived(entity, 'constraint_ratio')"},
       order_by="ratio", descending=True, limit=5)
```

> `Corvel to Arlen Trunkline` 1.10 · `Corvel 35 Flowline` 1.06 ·
> `Arlen 12 Flowline` 1.01 …

`constraint_ratio` is not stored anywhere. It is declared on `Pipeline` as
latest `inlet_pressure` (from the Parquet historian) over `mawp_kpa` (from the
SQLite registry), and computed when you ask. Ask `get_type("Pipeline")` and it
will tell you that itself.

**"What's behind that trunkline?"**

```python
traverse("pipeline:11", "feeds", direction="inbound", max_depth=3)
```

> 8 nodes — 3 wells, 4 pipeline segments, 1 compressor

`feeds` is one relationship reused the whole way up the chain
(well → flowline → trunkline → plant), so a single traverse answers "everything
upstream of the bottleneck" without knowing the topology in advance.

**"Which wells are deferring the most gas?"**

```python
select("entity.type == 'Well' && has_obs(entity, 'deferred_gas')",
       project={"deferred": "latest(entity, 'deferred_gas')"},
       order_by="deferred", descending=True, limit=5)
```

> `Arlen 012` 273,389 m³/d · `Corvel 022` 106,285 · `Corvel 018` 47,251

`deferred_gas` only exists because `seed_demo.py` ran the
`run_deferment_attribution` action, which wrote to a store the
`deferment_attribution` component owns — and that store federates straight back
in as an observation on `Well`. Reads and writes use the same ontology.

**"Raise a work order for that."**

```python
perform_action("raise_work_order", "defect:1", {"priority": "urgent"})
```

Writes a `WorkOrder` into the store owned by the `work_order_dispatch`
component, which federates back in as an ordinary EntityType. Priority defaults
from the defect's severity if you omit it. The seed already raises one against
each of the 8 open defects, and re-raising the same defect won't duplicate it —
so to watch the count move, try a `Well` or `Pipeline` id instead.

## What's in it

**17 EntityTypes**, every one deriving from a henosis base type:

| Base | Types |
|---|---|
| `PhysicalAsset` | `Well` (653) · `Pipeline` (389) · `Plant` · `Compressor` |
| `Location` | `Basin` · `Field` |
| `Actor` | `Operator` · `Crew` |
| `Event` | `Defect` · `WorkOrder` · `Activity` · `WellEvent` · `PlannedIntervention` · `CompletedIntervention` |
| `AbstractConcept` | `Formation` · `Licence` · `MaintenanceStrategy` |

Wells carry nine time-series properties (`gas_rate`, `water_cut`,
`tubing_head_pressure`, `deferred_gas`, …) and a derived `health_index`.

**Four source systems**, none of them henosis:

- `asset_register` — `data/entities.db`, SQLite: the asset registry.
- `scada_historian` — `data/observations/`, Parquet: the historian.
- `document_library` — `data/documents/`, files: a 3D wellhead model.
- `deferment_model` / `cmms` / `maintenance_planner` —
  `components/*.parquet`, owned by the logic components, federated back in.

**Five actions**, covering both routed-write forms:

| Action | Subject | Form |
|---|---|---|
| `run_deferment_attribution` | `Basin` | component |
| `schedule_maintenance` | `Basin` | component |
| `dispatch_schedule` | `Basin` | component |
| `run_production_allocation` | `Field` | `execute` — SQL against `asset_register` |
| `raise_work_order` | `Well` · `Pipeline` · `Compressor` · `Defect` | component |

The `execute` form routes SQL to the source system. The `component` form calls
a Python class in `components/` that owns its own store.

## Editing it

`legacy_fixtures.yaml` is the durable input — the wells, pipelines and licences
everything is generated from. `models/*.yaml` is the ontology. `data/`,
`.henosis/` and `components/*.parquet` are all regenerated by `seed_demo.py`
and gitignored, so change a model, re-run the seed, and ask again.

Pass `--no-actions` to seed and compile without running the actions, leaving
the component stores empty.

From an installed henosis with no checkout, `henosis init oil-gas`
scaffolds and seeds all of this into a new directory.
