"""Maintenance-scheduling logic component (SCHEDULING_DEMO_SPEC.md) — the
second demo arc: *"take the whole work-order backlog and build the schedule."*

This is a Primavera-P6-shaped scheduler. Where `work_order_dispatch` raises
orders one asset at a time (reactive), this turns the WHOLE backlog into a
resource-levelled activity network with a critical path — the network-solver app
of DEMO_SPEC.md §6 in its baby form. It reads three inputs no single system
holds together, then federates a schedule back:

  1. **Activities + durations** — each open WorkOrder becomes a P6 activity; its
     duration comes from urgency (urgent = 2 days, else 1).
  2. **Precedence logic from the physical network** — if one order's asset is
     upstream of another's on the `feeds` conveyance (`traverse(feeds, inbound)`),
     the upstream activity must finish first (you fix the source before the
     segment, and never shut in two connected assets at once). Those become P6
     finish-to-start dependencies — the DAG the critical path runs over.
  3. **Resources (crews)** — activities are levelled across the Crew roster so no
     crew runs more than its `jobs_per_day` concurrent jobs. A hard resourcing
     constraint straight out of the Crew entity.

It then runs the P6 core: CPM forward/backward passes for early/late dates,
**total float**, and the **critical path** (zero-float chain); a serial
resource-levelling pass in production-recovery priority order for the actual
planned dates and crew assignment. The critical path is driven by the biggest
production loss — the cross-app join back to the deferment component
(`Well.deferred_gas`, DEMO_SPEC.md §5.1).

Everything is read through the read-only engine (`list_entities`, `get_entity`,
`get_relationships`, `traverse`, `get_latest_observation`); the plan is written
to a store it OWNS (`schedule.parquet`), federated back as the Activity
EntityType. henosis stores nothing itself (Principle I). Swap the greedy leveller
for a real RCPSP optimiser and the interface is unchanged.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from henosis.components import ComponentContext, ComponentResult

# Ordinary ontology names the component author knows from their own YAML.
_FEEDS_REL = "feeds"
_ASSET_REL = "asset"
_DEFERRED_OBS = "deferred_gas"
_OUTPUT_STORE = "schedule"
_OPEN_STATUS = "open"

# Activity duration (working days) by work-order urgency — a P6 activity always
# carries a duration; the demo derives it from priority.
_DURATION_BY_PRIORITY = {"urgent": 5, "elevated": 3, "routine": 2}
_PRIORITY_RANK = {"urgent": 0, "elevated": 1, "routine": 2}


def _latest(engine, entity_id: str, prop: str) -> float:
    """Latest value of an observation, or 0.0 when the entity has no such data."""
    try:
        obs = engine.get_latest_observation(entity_id, prop)
    except Exception:
        return 0.0
    if obs is None or obs.value is None:
        return 0.0
    return float(obs.value)


def _upstream_assets(engine, asset_id: str) -> set[str]:
    """Every asset that feeds INTO this one — the upstream set on the `feeds`
    conveyance. Precedence runs upstream→downstream: an order on an upstream
    asset must finish before one on a downstream asset (fix the source first;
    never shut two connected assets in the same window)."""
    up: set[str] = set()
    try:
        trace = engine.traverse(asset_id, _FEEDS_REL, direction="inbound")
    except Exception:
        return up
    for node in trace.nodes:
        if node.id != asset_id:
            up.add(node.id)
    return up


def _production_recovery(engine, asset_id: str, asset_type: str) -> float:
    """Gas/day this order recovers if the constraint behind it clears. A Well
    order recovers its own deferred gas; a Pipeline/Compressor order sits on a
    shared conveyance, so it recovers the deferred gas of every well behind it
    (`traverse(feeds, inbound)` sum). This is the cross-app join to the deferment
    component — the loss it quantified becomes the schedule's priority."""
    if asset_type == "Well":
        return _latest(engine, asset_id, _DEFERRED_OBS)
    total = 0.0
    try:
        trace = engine.traverse(asset_id, _FEEDS_REL, direction="inbound")
    except Exception:
        return 0.0
    for node in trace.nodes:
        if node.entity_type == "Well":
            total += _latest(engine, node.id, _DEFERRED_OBS)
    return total


def _open_orders(engine) -> list[dict]:
    """The open work-order backlog, each an activity with asset, duration and
    production recovery. Orders with no resolvable asset are skipped."""
    acts: list[dict] = []
    for item in engine.list_entities("WorkOrder", limit=1000).items:
        try:
            wo = engine.get_entity(
                "WorkOrder",
                item.id,
                fields=["state.status", "state.priority", "identity.work_order",
                        "identity.name", "identity.description"],
            )
        except Exception:
            continue
        state = wo.state or {}
        if state.get("status") != _OPEN_STATUS:
            continue
        rels = engine.get_relationships(item.id, _ASSET_REL)
        if not rels.items:
            continue
        asset = rels.items[0].target
        ident = wo.identity or {}
        priority = state.get("priority") or "routine"
        acts.append(
            {
                "aid": item.id.split(":", 1)[-1],  # raw id → Activity/WorkOrder FK
                # A short title + a detail line, carried straight from the work
                # order (both already use the asset's friendly name).
                "name": ident.get("name") or ident.get("work_order") or item.id,
                "description": ident.get("description") or "",
                "work_order": ident.get("work_order") or item.id,
                "priority": priority,
                "duration": _DURATION_BY_PRIORITY.get(priority, 1),
                "asset_id": asset.id,
                "asset_type": asset.type,
                "recovery": _production_recovery(engine, asset.id, asset.type),
            }
        )
    return acts


def _crew_units(engine) -> list[dict]:
    """The crew roster expanded into resource units (a crew with jobs_per_day=2
    is two units that can each run one activity at a time). Each unit levels
    independently; its crew name labels the assignment."""
    units: list[dict] = []
    for item in engine.list_entities("Crew", limit=100).items:
        try:
            crew = engine.get_entity(
                "Crew", item.id, fields=["identity.name", "identity.jobs_per_day"]
            )
        except Exception:
            continue
        ident = crew.identity or {}
        raw = item.id.split(":", 1)[-1]
        for _ in range(int(ident.get("jobs_per_day") or 1)):
            units.append({"crew_id": raw, "name": ident.get("name") or item.id, "free_at": 0})
    return units


def _cpm(acts: list[dict], preds: dict[str, list[str]]) -> None:
    """Classic P6 CPM in place: forward pass (early start/finish), backward pass
    (late start/finish), total float and the critical-path flag. Logic-only —
    the resource-levelled dates come later; total_float here is the schedule
    logic's float, exactly as P6 reports it in the activity network."""
    by_id = {a["aid"]: a for a in acts}
    succs: dict[str, list[str]] = {a["aid"]: [] for a in acts}
    for aid, ps in preds.items():
        for p in ps:
            succs[p].append(aid)

    # Forward pass in topological order (an activity after all its predecessors).
    order = _topo(acts, preds)
    for aid in order:
        a = by_id[aid]
        a["es"] = max((by_id[p]["ef"] for p in preds[aid]), default=0)
        a["ef"] = a["es"] + a["duration"]
    project = max((a["ef"] for a in acts), default=0)

    # Backward pass.
    for aid in reversed(order):
        a = by_id[aid]
        a["lf"] = min((by_id[s]["ls"] for s in succs[aid]), default=project)
        a["ls"] = a["lf"] - a["duration"]
        a["total_float"] = a["ls"] - a["es"]
        a["is_critical"] = a["total_float"] == 0


def _topo(acts: list[dict], preds: dict[str, list[str]]) -> list[str]:
    """Topological order of the activity DAG (Kahn). The precedence graph is
    acyclic by construction — `feeds` is a directed conveyance."""
    indeg = {a["aid"]: len(preds[a["aid"]]) for a in acts}
    ready = [aid for aid, d in indeg.items() if d == 0]
    succs: dict[str, list[str]] = {a["aid"]: [] for a in acts}
    for aid, ps in preds.items():
        for p in ps:
            succs[p].append(aid)
    order: list[str] = []
    while ready:
        aid = ready.pop(0)
        order.append(aid)
        for s in succs[aid]:
            indeg[s] -= 1
            if indeg[s] == 0:
                ready.append(s)
    # Any leftover (shouldn't happen) appended so nothing is dropped.
    order += [a["aid"] for a in acts if a["aid"] not in order]
    return order


class MaintenanceSchedule:
    """The declared component. `run` is the whole contract."""

    def run(self, ctx: ComponentContext) -> ComponentResult:
        engine = ctx.open_engine()  # read-only; a component may not mutate sources
        params = ctx.job.params or {}
        base = datetime.fromisoformat(str(params.get("schedule_start")))

        acts = _open_orders(engine)
        units = _crew_units(engine)

        # Precedence from the physical network: a precedes b when a's asset is
        # upstream of b's. Build the full relation (for CPM) and the single
        # driving predecessor (the binding one — a clean edge for the graph).
        upstream = {a["aid"]: _upstream_assets(engine, a["asset_id"]) for a in acts}
        preds: dict[str, list[str]] = {}
        for b in acts:
            preds[b["aid"]] = [
                a["aid"] for a in acts
                if a["aid"] != b["aid"] and a["asset_id"] in upstream[b["aid"]]
            ]

        _cpm(acts, preds)

        # Resource levelling — serial schedule generation. Process in CPM early-
        # start order (keeps predecessors first), breaking ties by production
        # recovery then urgency. Each activity starts at the later of its
        # predecessors' finishes and the earliest free crew unit.
        by_id = {a["aid"]: a for a in acts}
        order = sorted(
            acts,
            key=lambda a: (a["es"], -a["recovery"], _PRIORITY_RANK.get(a["priority"], 9), a["aid"]),
        )
        for a in order:
            ready_day = max((by_id[p]["planned_end_excl"] for p in preds[a["aid"]]), default=0)
            unit = min(units, key=lambda u: (max(u["free_at"], ready_day), u["crew_id"]))
            start = max(unit["free_at"], ready_day)
            a["planned_start_day"] = start
            a["planned_end_excl"] = start + a["duration"]
            a["crew_id"] = unit["crew_id"]
            a["crew_name"] = unit["name"]
            unit["free_at"] = a["planned_end_excl"]

        rows: list[dict] = []
        for a in acts:
            driver = max(preds[a["aid"]], key=lambda p: by_id[p]["ef"], default=None)
            start_day = a["planned_start_day"]
            rows.append(
                {
                    "id": a["aid"],  # one activity row per work order (stable)
                    "activity_id": f"A{a['aid']}",
                    "name": a["name"],
                    "description": a["description"],
                    "work_order_id": a["aid"],
                    "planned_start": (base + timedelta(days=start_day)).isoformat(),
                    # inclusive last working day = start + duration - 1
                    "planned_finish": (
                        base + timedelta(days=a["planned_end_excl"] - 1)
                    ).isoformat(),
                    "duration_days": a["duration"],
                    "total_float_days": a["total_float"],
                    "is_critical": bool(a["is_critical"]),
                    "priority": a["priority"],
                    "crew_id": a["crew_id"],
                    "crew_name": a["crew_name"],
                    "asset_id": a["asset_id"],
                    "asset_type": a["asset_type"],
                    "production_recovery_m3d": round(a["recovery"], 1),
                    "predecessor_id": driver or "",  # driving predecessor (may be empty)
                    "predecessor_count": len(preds[a["aid"]]),
                    "status": "scheduled",
                }
            )

        writer = ctx.output(_OUTPUT_STORE)
        writer.write(rows)
        n = writer.commit()
        return ComponentResult(
            run_id=ctx.job.run_id,
            status="completed",
            output_store=_OUTPUT_STORE,
            rows_written=n,
        )
