"""Availability-assessment logic component: can this aircraft fly, and if not, why?

Walks the aircraft's `parts` tree (aircraft -> systems -> components), rolls
each component's condition up into its system against the system's
`required_serviceable` count, then applies each system's dispatch rule:

  - a failed `no_go` system grounds the aircraft;
  - a failed `go_if` system restricts it while its defect is deferred, and
    grounds it once the deferral has expired;
  - a planned check in progress grounds it regardless.

The cause separates repair from supply: a grounding defect whose work order is
waiting on a part is `awaiting_parts`, not `maintenance`.

Writes two stores it owns, federated back in as observations:
`availability.parquet` (Aircraft) and `system_status.parquet` (AircraftSystem).
Rows accumulate, one per entity per assessment, so the status has a history.
"""

from __future__ import annotations

from datetime import UTC, datetime

from henosis.components import ComponentContext, ComponentResult

_TREE_REL = "parts"
_ACTIVE_WO = {"open", "in_progress", "awaiting_parts"}
_CHECK_NAMES = {
    "a_check": "A-check",
    "c_check": "C-check",
    "engine_change": "engine change",
    "landing_gear_overhaul": "landing gear overhaul",
}
_RANK = {"available": 0, "restricted": 1, "grounded": 2}


def _raw(entity_id: str) -> str:
    return entity_id.split(":", 1)[-1]


def _parse(value) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _by_ids(engine, type_: str, ids: list[str]):
    if not ids:
        return []
    quoted = ",".join(f"'{i}'" for i in ids)
    return engine.select(f"entity.id in [{quoted}]", types=[type_], limit=len(ids) + 10).items


def _read_existing(path, entity_id: str, assessed_at: str) -> list[dict]:
    if not path.exists():
        return []
    import pyarrow.parquet as pq

    rows = pq.read_table(path).to_pylist()
    return [
        r
        for r in rows
        if r.get("entity_id")
        and not (r["entity_id"] == entity_id and r["assessed_at"] == assessed_at)
    ]


class AvailabilityAssessment:
    """The declared component. `run` is the whole contract."""

    def run(self, ctx: ComponentContext) -> ComponentResult:
        engine = ctx.open_engine()
        aircraft_id = ctx.job.entity_id
        params = ctx.job.params or {}
        now = _parse(params.get("assessed_at")) or datetime.now(UTC).replace(microsecond=0)
        assessed_at = now.isoformat()

        trace = engine.traverse(
            aircraft_id, _TREE_REL, direction="outbound", max_depth=3, max_nodes=500
        )
        system_ids = [n.id for n in trace.nodes if n.entity_type == "AircraftSystem"]
        component_ids = [n.id for n in trace.nodes if n.entity_type == "Component"]
        system_of = {e.to_id: e.from_id for e in trace.edges if e.to_id in set(component_ids)}

        systems = {e.id: e for e in _by_ids(engine, "AircraftSystem", system_ids)}
        components = {e.id: e for e in _by_ids(engine, "Component", component_ids)}
        defects_by_component, wo_by_defect = self._open_defects(engine, aircraft_id)

        system_rows: list[dict] = []
        verdicts: list[tuple[str, str, str]] = []  # (status, cause, reason)
        for sid, system in systems.items():
            ident = system.identity or {}
            parts = [c for cid, c in components.items() if system_of.get(cid) == sid]
            down = [c for c in parts if (c.state or {}).get("condition") == "unserviceable"]
            required = int(ident.get("required_serviceable") or len(parts))
            working = len(parts) - len(down)
            status = "failed" if working < required else "degraded" if down else "operational"
            system_rows.append(
                {
                    "entity_id": _raw(sid),
                    "assessed_at": assessed_at,
                    "status": status,
                    "reason": ", ".join(self._label(c) for c in down),
                }
            )
            if status != "failed":
                continue
            verdicts.append(
                self._verdict(ident, system, down, defects_by_component, wo_by_defect, now)
            )

        check = self._check_in_progress(engine, aircraft_id, now)
        if check is not None:
            verdicts.append(check)

        if verdicts:
            status, cause, reason = max(verdicts, key=lambda v: _RANK[v[0]])
            others = [v[2] for v in verdicts if v[2] != reason]
            if others:
                reason += f" (also: {'; '.join(others)})"
        else:
            degraded = [r for r in system_rows if r["status"] == "degraded"]
            status, cause = "available", "none"
            reason = (
                "Degraded but within redundancy: "
                + "; ".join(
                    f"{systems['system:' + r['entity_id']].identity.get('name')} ({r['reason']})"
                    for r in degraded
                )
                if degraded
                else ""
            )

        aircraft_row = {
            "entity_id": _raw(aircraft_id),
            "assessed_at": assessed_at,
            "status": status,
            "cause": cause,
            "reason": reason,
        }
        writer = ctx.output("availability")
        writer.write(
            _read_existing(writer.path, aircraft_row["entity_id"], assessed_at) + [aircraft_row]
        )
        n = writer.commit()
        sys_writer = ctx.output("system_status")
        mine = {r["entity_id"] for r in system_rows}
        kept = [
            r
            for r in _read_existing(sys_writer.path, "", "")
            if not (r["entity_id"] in mine and r["assessed_at"] == assessed_at)
        ]
        sys_writer.write(kept + system_rows)
        n += sys_writer.commit()
        return ComponentResult(
            run_id=ctx.job.run_id, status="completed", output_store="availability", rows_written=n
        )

    @staticmethod
    def _label(component) -> str:
        ident = component.identity or {}
        return f"{ident.get('name')} ({ident.get('serial_no')})"

    def _open_defects(self, engine, aircraft_id: str):
        """Open and deferred defects on this aircraft, keyed by component, and
        the active work order remediating each."""
        rels = engine.get_relationships(
            aircraft_id, "aircraft", direction="inbound", target_type="Defect"
        )
        defect_ids = [r.target.id for r in rels.items]
        defects = [
            d
            for d in _by_ids(engine, "Defect", defect_ids)
            if (d.state or {}).get("status") != "closed"
        ]
        by_component: dict[str, list] = {}
        for d in defects:
            comp = engine.get_relationships(d.id, "component").items
            if comp:
                by_component.setdefault(comp[0].target.id, []).append(d)
        wo_by_defect: dict[str, object] = {}
        for d in defects:
            for r in engine.get_relationships(d.id, "remediates", direction="inbound").items:
                wo = engine.get_entity("WorkOrder", r.target.id)
                if (wo.state or {}).get("status") in _ACTIVE_WO:
                    wo_by_defect[d.id] = wo
        return by_component, wo_by_defect

    def _verdict(self, ident, system, down, defects_by_component, wo_by_defect, now):
        """Status, cause and the chain behind one failed system."""
        name = ident.get("name")
        component = down[0]
        defects = defects_by_component.get(component.id, [])
        defect = defects[0] if defects else None
        wo = wo_by_defect.get(defect.id) if defect else None
        chain = [name, self._label(component) + " unserviceable"]
        if defect:
            chain.append(
                f"defect {defect.identity.get('defect_no')}: {defect.identity.get('name')}"
            )
        if wo:
            wo_status = wo.state.get("status")
            eta = _parse(wo.identity.get("part_eta"))
            chain.append(
                f"{wo.identity.get('work_order')} {wo_status.replace('_', ' ')}"
                + (f", part due {eta:%d %b}" if wo_status == "awaiting_parts" and eta else "")
            )
        reason = " → ".join(chain)

        if ident.get("dispatch_rule") == "go_if" and defect is not None:
            until = _parse(defect.identity.get("deferred_until"))
            if (defect.state or {}).get("status") == "deferred" and until and until >= now:
                return (
                    "restricted",
                    "deferred_item",
                    f"{reason}; deferred to {until:%d %b}: {ident.get('restriction')}",
                )
            if until and until < now:
                return ("grounded", "deferral_expired", f"{reason}; deferral expired {until:%d %b}")
        cause = (
            "awaiting_parts"
            if wo is not None and wo.state.get("status") == "awaiting_parts"
            else "maintenance"
        )
        return ("grounded", cause, reason)

    @staticmethod
    def _check_in_progress(engine, aircraft_id: str, now: datetime):
        rels = engine.get_relationships(
            aircraft_id, "aircraft", direction="inbound", target_type="MaintenanceCheck"
        )
        for r in rels.items:
            check = engine.get_entity("MaintenanceCheck", r.target.id)
            start, finish = (
                _parse(check.identity.get("planned_start")),
                _parse(check.identity.get("planned_finish")),
            )
            if start and finish and start <= now < finish:
                kind = _CHECK_NAMES.get(check.identity.get("check_type"), "check")
                return (
                    "grounded",
                    "scheduled_check",
                    f"In {kind} {check.identity.get('check_no')} until {finish:%d %b}",
                )
        return None
