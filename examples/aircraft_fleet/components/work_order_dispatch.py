"""Work-order dispatch logic component: raise a work order on an aircraft, a
component, or a defect (the order then targets the defect's aircraft).

Writes to `work_orders.parquet`, a store it owns, which federates back in as
the WorkOrder type. The store accumulates; raising again on the same subject
replaces that subject's order.
"""

from __future__ import annotations

from datetime import UTC, datetime

from henosis.components import ComponentContext, ComponentResult

_PRIORITY_BY_SEVERITY = {"critical": "urgent", "warning": "elevated", "info": "routine"}


def _read_existing(path) -> list[dict]:
    if not path.exists():
        return []
    import pyarrow.parquet as pq

    return [r for r in pq.read_table(path).to_pylist() if r.get("id")]


def _raw(entity_id: str) -> str:
    return entity_id.split(":", 1)[-1]


class WorkOrderDispatch:
    def run(self, ctx: ComponentContext) -> ComponentResult:
        engine = ctx.open_engine()
        subject_id, subject_type = ctx.job.entity_id, ctx.job.entity_type
        params = ctx.job.params or {}
        raised_at = str(
            params.get("raised_at") or datetime.now(UTC).replace(microsecond=0).isoformat()
        )

        defect_id = None
        priority = params.get("priority") or "routine"
        if subject_type == "Defect":
            defect = engine.get_entity("Defect", subject_id)
            defect_id = _raw(subject_id)
            priority = params.get("priority") or _PRIORITY_BY_SEVERITY.get(
                (defect.state or {}).get("severity"), "routine"
            )
            aircraft = engine.get_relationships(subject_id, "aircraft").items[0].target.id
            description = (
                f"Rectify {defect.identity.get('defect_no')}: {defect.identity.get('name')}"
            )
        elif subject_type == "Component":
            component = engine.get_entity("Component", subject_id)
            aircraft = engine.get_relationships(subject_id, "aircraft").items[0].target.id
            description = (
                f"Work on {component.identity.get('name')} ({component.identity.get('serial_no')})"
            )
        else:
            aircraft = subject_id
            description = f"Work on {_raw(subject_id)}"

        wo_id = f"R-{_raw(subject_id)}"
        row = {
            "id": wo_id,
            "work_order": f"WO-{wo_id}",
            "raised_at": raised_at,
            "completed_at": None,
            "description": description,
            "labour_hours": None,
            "labour_cost": None,
            "parts_cost": None,
            "total_cost": None,
            "part_eta": None,
            "status": "open",
            "priority": priority,
            "aircraft_id": _raw(aircraft),
            "defect_id": defect_id,
            "subject_id": subject_id,
        }
        writer = ctx.output("work_orders")
        kept = [r for r in _read_existing(writer.path) if r.get("id") != wo_id]
        writer.write(kept + [row])
        n = writer.commit()
        return ComponentResult(
            run_id=ctx.job.run_id, status="completed", output_store="work_orders", rows_written=n
        )
