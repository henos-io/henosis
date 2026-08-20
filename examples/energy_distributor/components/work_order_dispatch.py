"""Work-order dispatch logic component — the closed-loop rung: surface a
critical defect, then *raise the work order*.

The top-level `raise_work_order` Action binds this component. Its subject is
polymorphic (Transformer | Feeder | DistributionTransformer | ZoneSubstation |
Defect):

  - subject is a **Defect** → read the defect (type, severity), resolve the
    transformer it sits on via the `on_asset` relationship, and raise a
    remediating order;
  - subject is a **Transformer/Feeder/DistributionTransformer/ZoneSubstation**
    → the subject IS the asset; raise an order directly against it,
    remediating no defect.

Either way it writes a work order to a store it OWNS (`work_orders.parquet`),
which the `work_order_store` connection federates back in as the WorkOrder
EntityType.

henosis stores nothing itself (Principle I): the component is the prototype's
source of record. In production this same action would route to a real EAM/CMMS
via the REST connector — the handler changes, the ontology and the
Approve→dispatch flow do not. Mirrors cooper_basin's work_order_dispatch.

The store ACCUMULATES: each raise reads the existing orders, replaces any prior
order for the same subject (so re-approving is idempotent), and rewrites the
whole file. Work-order numbering is derived from the defect id (defect:5 →
WO-2005), so it is stable across re-runs.
"""

from __future__ import annotations

from datetime import UTC, datetime

from henosis.components import ComponentContext, ComponentResult

_ASSET_REL = "on_asset"
_OUTPUT_STORE = "work_orders"

# Defect severity → work-order urgency (the ontology's two enums).
_PRIORITY_BY_SEVERITY = {"critical": "urgent", "warning": "elevated", "info": "routine"}


def _read_existing(path) -> list[dict]:
    """Current orders in the owned store, or [] when it is the empty bootstrap.
    The store is the component's own file, so reading it back is legitimate —
    this is accumulation, not a source read."""
    if not path.exists():
        return []
    import pyarrow.parquet as pq

    rows = pq.read_table(path).to_pylist()
    # The seed's empty bootstrap has zero rows; nothing to filter.
    return [r for r in rows if r.get("id")]


def _raised_at(params: dict) -> str:
    return str(params.get("raised_at") or datetime.now(UTC).replace(microsecond=0).isoformat())


class WorkOrderDispatch:
    """The declared component. `run` is the whole contract."""

    def run(self, ctx: ComponentContext) -> ComponentResult:
        engine = ctx.open_engine()  # read-only; a component may not mutate sources
        subject_id = ctx.job.entity_id  # e.g. "defect:5" or "transformer:12"
        subject_type = ctx.job.entity_type
        params = ctx.job.params or {}

        if subject_type == "Defect":
            row = self._order_from_defect(engine, subject_id, params)
        else:
            # The subject IS the asset (a Transformer/Feeder/Substation) — raise
            # directly, no defect remediated. Polymorphic subject: the same
            # action, a different subject type.
            row = self._order_from_asset(engine, subject_type, subject_id, params)

        # The uniform subject edge (WorkOrder.subject) — the fully-qualified id
        # of whatever the order was raised on, regardless of subject type. Lets
        # a selected work order traverse to its subject in the graph / on the map.
        row["subject_id"] = subject_id
        row["subject_type"] = subject_type

        writer = ctx.output(_OUTPUT_STORE)
        # Idempotent per work-order id (stable per subject): re-approving replaces.
        kept = [r for r in _read_existing(writer.path) if r.get("id") != row["id"]]
        writer.write(kept + [row])
        n = writer.commit()
        return ComponentResult(
            run_id=ctx.job.run_id,
            status="completed",
            output_store=_OUTPUT_STORE,
            rows_written=n,
        )

    def _order_from_defect(self, engine, defect_id: str, params: dict) -> dict:
        """Work order remediating a defect — resolves the transformer the defect
        sits on via the `on_asset` relationship."""
        defect = engine.get_entity("Defect", defect_id)
        identity = defect.identity or {}
        state = defect.state or {}
        severity = state.get("severity", "warning")
        priority = params.get("priority") or _PRIORITY_BY_SEVERITY.get(severity, "routine")

        rels = engine.get_relationships(defect_id, _ASSET_REL)
        if not rels.items:
            raise ValueError(f"defect {defect_id!r} has no asset to raise a work order against")
        asset = rels.items[0].target

        raw = defect_id.split(":", 1)[-1]
        wo_id = f"2{int(raw):03d}" if raw.isdigit() else f"2-{raw}"
        defect_type = identity.get("defect_type") or "defect"
        return {
            "id": wo_id,
            "work_order": f"WO-{wo_id}",
            "raised_at": _raised_at(params),
            "description": (
                f"Remediate {defect_type} — {identity.get('name', defect_id)} on {asset.id}"
            ),
            "status": "open",
            "priority": priority,
            "asset_id": asset.id,
            "asset_type": asset.type,
            "defect_id": raw,  # raw FK; WorkOrder.remediates adds the "defect:" prefix
            "defect_type": defect_type,
        }

    def _order_from_asset(self, engine, subject_type: str, asset_id: str, params: dict) -> dict:
        """Work order raised directly on an asset (Transformer/Feeder/Substation)
        — no defect remediated. The subject entity IS the asset."""
        asset = engine.get_entity(subject_type, asset_id)
        identity = asset.identity or {}
        name = identity.get("name", asset_id)
        raw = asset_id.split(":", 1)[-1]
        wo_id = f"A-{raw}"  # distinct namespace from defect-derived ids
        return {
            "id": wo_id,
            "work_order": f"WO-{wo_id}",
            "raised_at": _raised_at(params),
            "description": f"Work order on {name} ({asset_id})",
            "status": "open",
            "priority": params.get("priority") or "routine",
            "asset_id": asset_id,
            "asset_type": subject_type,
            "defect_id": None,  # no remediated defect — raised directly on the asset
            "defect_type": None,
        }
