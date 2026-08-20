"""Schedule-dispatch logic component (SCHEDULING_DEMO_SPEC.md, Act 2 step 10) —
the closing rung of the scheduling arc: *"…and dispatch it."*

`maintenance_schedule` builds next period's plan and writes it to a store it
OWNS (`components/schedule.parquet`, federated back as the Activity EntityType,
every activity `scheduled`). Dispatching commits that plan to the field: this
component reads the schedule store back and transitions every `scheduled`
activity to `in_progress` — the same enum the Activity type already carries — so
the Gantt re-reads as a committed, in-flight plan. It rewrites the SAME store
maintenance_schedule owns (a status transition on the plan, not a new store),
preserving every other column so the Activity binding still resolves unchanged.

henosis stores nothing itself (Principle I): the schedule store is the
prototype's source of record. In production this same action would route to the
planning/CMMS system via the REST connector (SCHEDULING_DEMO_SPEC.md) — the
handler changes, the ontology and the schedule→dispatch flow do not.

Idempotent: dispatching an already-dispatched plan is a no-op (no `scheduled`
rows left to flip). Reading the owned store back is legitimate accumulation —
the same pattern work_order_dispatch uses — not a source read.
"""

from __future__ import annotations

from datetime import UTC, datetime

from henosis.components import ComponentContext, ComponentResult

_OUTPUT_STORE = "schedule"
_SCHEDULED = "scheduled"
_DISPATCHED = "in_progress"


def _read_existing(path) -> list[dict]:
    """Current plan rows in the owned schedule store, or [] when it is the empty
    bootstrap. The store is written by maintenance_schedule; reading it back to
    transition status is legitimate (this component shares the store)."""
    if not path.exists():
        return []
    import pyarrow.parquet as pq

    rows = pq.read_table(path).to_pylist()
    return [r for r in rows if r.get("id")]


class ScheduleDispatch:
    """The declared component. `run` is the whole contract."""

    def run(self, ctx: ComponentContext) -> ComponentResult:
        # No engine read needed — dispatch operates purely on the plan the
        # schedule component already federated. (open_engine is still available
        # to a handler that wanted to re-validate against live data.)
        params = ctx.job.params or {}
        dispatched_at = str(
            params.get("dispatched_at") or datetime.now(UTC).replace(microsecond=0).isoformat()
        )

        writer = ctx.output(_OUTPUT_STORE)
        rows = _read_existing(writer.path)
        if not rows:
            # Nothing planned yet — don't clobber the store's schema with an
            # empty table; just report a no-op.
            return ComponentResult(
                run_id=ctx.job.run_id,
                status="completed",
                output_store=_OUTPUT_STORE,
                rows_written=0,
                message="no schedule to dispatch — run schedule_maintenance first",
            )

        dispatched = 0
        for row in rows:
            if row.get("status") == _SCHEDULED:
                row["status"] = _DISPATCHED
                # Stamp the commit time on every row we flip. The Activity
                # binding doesn't map this column, so it's carried harmlessly —
                # available if a later dispatched_at field is added to the type.
                row["dispatched_at"] = dispatched_at
                dispatched += 1

        writer.write(rows)
        n = writer.commit()
        return ComponentResult(
            run_id=ctx.job.run_id,
            status="completed",
            output_store=_OUTPUT_STORE,
            rows_written=n,
            message=f"dispatched {dispatched} activit{'y' if dispatched == 1 else 'ies'}",
        )
