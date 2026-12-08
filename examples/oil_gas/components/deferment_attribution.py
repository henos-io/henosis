"""Deferment-attribution logic component: how much gas is deferred, and behind what?

Ranks the constrained pipeline segments (inlet pressure over MAWP above a
threshold), walks the `feeds` network inbound from each to the wells behind it,
and attributes each well's deferment (well-test potential minus actual gas rate)
to the most constrained segment it sits behind.

Writes `deferment.parquet`, a store it owns, read back as `Well.deferred_gas`.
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
                        # (well:arlen-12), and the deferment_model federation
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
