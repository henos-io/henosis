"""Deferment-attribution logic component (DEMO_SPEC.md §5.1) — the demo's
centrepiece question: *"how much gas are we deferring today, and where's the
bottleneck?"*

This is unanswerable by search and unanswerable by a single `select`: it needs
the physical network *and* per-well production math. The component:

  1. ranks the constrained segments (Pipeline.state.constraint_ratio ≥ a
     threshold — a live inlet_pressure over mawp_kpa);
  2. for each, walks the `feeds` conveyance network INBOUND to the producing
     wells behind it;
  3. attributes each well's deferment (well-test potential − actual gas_rate)
     to the binding constraint — the highest-ratio segment it sits behind.

It reads everything through the read-only engine handle (`traverse`,
`get_entity`, `get_latest_observation`) and writes the result to a store it
OWNS (`deferment.parquet`), which the `deferment_model` connection federates
back in as `Well.deferred_gas`. henosis stores nothing itself (Principle I).

The network-solver app in DEMO_SPEC.md §6 is this same shape — traverse →
per-node compute → federate back — with a hydraulic solve in place of the
potential-minus-actual arithmetic.
"""

from __future__ import annotations

from henosis.components import ComponentContext, ComponentResult

# Ordinary ontology names the component author knows from their own YAML.
_FEEDS_REL = "feeds"
_ACTUAL_OBS = "gas_rate"
_POTENTIAL_OBS = "test_gas_rate"
_CONSTRAINT_STATE = "constraint_ratio"
_OUTPUT_STORE = "deferment"
_DEFAULT_THRESHOLD = 1.0  # constraint_ratio ≥ 1.0 ⇒ segment at/over its mawp


def _latest(engine, entity_id: str, prop: str) -> float | None:
    """Latest value of an observation, or None when the well has no such data."""
    try:
        obs = engine.get_latest_observation(entity_id, prop)
    except Exception:
        return None
    if obs is None or obs.value is None:
        return None
    return float(obs.value)


def _constrained_segments(engine, threshold: float) -> list[dict]:
    """Every pipeline segment whose live constraint_ratio ≥ threshold, ranked
    most-constrained first. A segment with no mawp yields a NULL ratio and is
    skipped."""
    segments: list[dict] = []
    for item in engine.list_entities("Pipeline", limit=1000).items:
        try:
            e = engine.get_entity(
                "Pipeline", item.id, fields=["state.constraint_ratio", "identity.name"]
            )
        except Exception:
            continue
        ratio = (e.state or {}).get(_CONSTRAINT_STATE)
        if ratio is None or float(ratio) < threshold:
            continue
        segments.append(
            {"id": item.id, "name": (e.identity or {}).get("name"), "ratio": float(ratio)}
        )
    segments.sort(key=lambda s: -s["ratio"])
    return segments


def _well_deferment(engine, well_id: str) -> tuple[float, float, float] | None:
    """(potential, actual, deferred) for a well, or None when it has no well
    test to establish an unconstrained potential."""
    potential = _latest(engine, well_id, _POTENTIAL_OBS)
    if potential is None:
        return None
    actual = _latest(engine, well_id, _ACTUAL_OBS) or 0.0
    return potential, actual, potential - actual


class DefermentAttribution:
    """The declared component. `run` is the whole contract."""

    def run(self, ctx: ComponentContext) -> ComponentResult:
        engine = ctx.open_engine()  # read-only; a component may not mutate sources
        production_date = str(ctx.job.params.get("production_date") or "")
        threshold = float(ctx.job.params.get("constraint_threshold") or _DEFAULT_THRESHOLD)

        segments = _constrained_segments(engine, threshold)

        rows: list[dict] = []
        claimed: set[str] = set()  # a well attributes to its highest-ratio constraint
        for seg in segments:
            trace = engine.traverse(seg["id"], _FEEDS_REL, direction="inbound")
            for node in trace.nodes:
                if node.entity_type != "Well" or node.id in claimed:
                    continue
                deferred = _well_deferment(engine, node.id)
                if deferred is None:
                    continue
                potential, actual, gap = deferred
                if gap <= 0:
                    continue  # producing at/above potential — nothing deferred
                claimed.add(node.id)
                raw_id = node.id.split(":", 1)[-1]
                rows.append(
                    {
                        "production_date": production_date,
                        # Raw id as TEXT — well ids are identifiers, not ints
                        # (well:moomba-12), and the deferment_model federation
                        # joins Well.deferred_gas on this raw `well_id` column
                        # (well.yaml). A numeric cast makes the column mixed-type.
                        "well_id": raw_id,
                        "well": node.id,
                        "constraining_segment": seg["id"],
                        "segment_name": seg["name"],
                        "constraint_ratio": round(seg["ratio"], 4),
                        "potential_gas_m3d": round(potential, 1),
                        "actual_gas_m3d": round(actual, 1),
                        "deferred_gas_m3d": round(gap, 1),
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
