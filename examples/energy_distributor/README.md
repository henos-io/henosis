# Energy distributor — electricity distribution network

A synthetic electricity network you can interrogate: service areas holding zone
substations, which feed HV feeders down through distribution transformers to
connection points (NMIs), many with rooftop solar. Modelled on greater
Adelaide.

Like `../halcyon_basin/`, nothing is copied into henosis — it reads a SQLite
asset register and a folder of Parquet SCADA/AMI telemetry at query time. The
two examples share all their machinery and none of their domain, which is the
useful thing about having both: what changes between them is the ontology, not
the engine.

This one is smaller. If you are new to henosis, halcyon_basin is the fuller
tour.

## Run it

Needs henosis installed (`uv sync` or `pip install -e .` from the repo root).

```bash
python seed_demo.py          # build the source systems, compile, run actions, index the graph
henosis canvas               # canvas, REST and MCP on http://127.0.0.1:8000
henosis serve --mcp          # the same, without opening a browser
```

Safe to re-run — everything under `data/` is rebuilt from scratch. With
`serve --mcp` running, point an agent at `http://127.0.0.1:8000/mcp` and ask
the questions below in plain English.

## What you can ask it

A feeder can run out of room in two opposite directions — too much load at the
evening peak, too much solar export at midday. The network models both, and
the outputs below are from an actual run.

**"Which feeders are thermally constrained?"**

```python
select("entity.type == 'Feeder'",
       project={"util": "derived(entity, 'utilisation_ratio')"},
       order_by="util", descending=True, limit=5)
```

> `BA18 Feeder 2` 1.08 · `HI17 Feeder 2` 1.05 · `ME01 Feeder 3` 1.02 …

**"Which are running out of voltage headroom for solar?"**

```python
select("entity.type == 'Feeder'",
       project={"hr": "derived(entity, 'voltage_headroom')"},
       order_by="hr", limit=5)
```

> `ME11 Feeder 1` −0.0136 · `ME12 Feeder 2` −0.0130 · `HI15 Feeder 2` −0.0122

Negative means the midday maximum has pushed past the allowed band. Neither
ratio is stored — both are declared on `Feeder` and computed from `load_current`,
`export_flow` and `max_voltage` when you ask. The two lists are different
feeders, which is the point: one network, two unrelated ways to run out of room.

**"Who is behind the worst one?"**

```python
traverse("feeder:44", "feeds", direction="outbound", max_depth=3)
```

> 16 nodes — 3 distribution transformers, 12 connection points

`feeds` is a single relationship reused at every tier, so one traverse walks
the whole supply chain:

```
ServiceArea ─contains─ ZoneSubstation ─feeds─ Feeder
                                                 │ feeds
                                 DistributionTransformer
                                                 │ feeds
                                        ConnectionPoint (NMI + rooftop PV)
```

**"Raise a work order on it."**

```python
perform_action("raise_work_order", "feeder:44", {"priority": "elevated"})
```

Creates a `WorkOrder` entity in the store owned by the `work_order_dispatch`
component, which federates back in as an ordinary EntityType. The seed leaves
112 of them already raised against the network's open defects.

## What's in it

**10 EntityTypes:**

| Base | Types |
|---|---|
| `PhysicalAsset` | `Feeder` (56) · `ZoneSubstation` (23) · `Transformer` (75) · `DistributionTransformer` (171) · `ConnectionPoint` (601) |
| `Location` | `ServiceArea` (7) |
| `Actor` | `Operator` (2) |
| `Event` | `Defect` (112) · `Outage` (35) · `WorkOrder` |

`Feeder` is the type worth reading — three observations and the two derived
ratios above.

Transformer rows deliberately keep their legacy column names (`rating_kva`,
`status_code`), which the model normalizes with `expr:` transforms. That is
what those transforms are for: the source system does not have to change.

**Four source systems:**

- `network_gis` — `data/assets.db`, SQLite: the asset register.
- `scada_historian` — `data/observations/`, Parquet: the SCADA/AMI historian.
- `document_library` — `data/documents/`, files: 3D substation and transformer models.
- `cmms` — `components/work_orders.parquet`, owned by the
  `work_order_dispatch` component.

**One action.** `raise_work_order` takes a `Transformer`, `Feeder`,
`DistributionTransformer` or `ZoneSubstation` — raised directly on the asset —
or a `Defect`, raised on the asset the defect sits on and remediating it.
Priority defaults from the defect's severity.

## Editing it

There is no fixtures file here: `seed_demo.py` builds the network
programmatically from a seeded RNG, so it is the same network every run.
`models/*.yaml` is the ontology. `data/`, `.henosis/` and
`components/work_orders.parquet` are regenerated and gitignored — change a
model, re-run the seed, ask again.

From an installed henosis with no checkout, `henosis init energy-distributor`
scaffolds and seeds all of this into a new directory.
