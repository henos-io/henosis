"""Schedule-dispatch logic component: commit the planned maintenance schedule.

Moves every `scheduled` activity in `schedule.parquet` (the store
maintenance_schedule writes) to `in_progress`, keeping every other column.
Dispatching an already-dispatched plan changes nothing.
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
