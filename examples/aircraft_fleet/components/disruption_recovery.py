"""Disruption-recovery logic component: a plan to cover every at-risk flight.

Works through the upcoming at-risk flights in departure order, keeping a timeline per aircraft
and per crew member, so a spare given to one flight is not offered to another that overlaps:

  - an aircraft problem (out of service, out of position, station equipment) gets another
    available aircraft of the same type (none with a deferred item) that is free across the
    flight with turnaround either side, can get to the departure airport in time (a ferry
    flight is planned when it isn't already there), and whose own next flight still departs
    from where this one lands; a misplaced aircraft can be ferried back itself;
  - an unavailable crew member gets someone in the same role, base and type rating who is free
    and not unavailable, standby first.

Writes `recovery.parquet`, a store it owns, read back as the RecoveryAction type: one proposal
per flight, replacing the previous plan. Nothing changes in the source systems until a person
applies a proposal through the approval-gated actions.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from henosis.components import ComponentContext, ComponentResult

TURN = timedelta(minutes=30)
HORIZON = timedelta(days=6)
SPEED_KMH = {"737-800": 780.0}
DEFAULT_SPEED = 480.0
AIRCRAFT_RISKS = {"aircraft_out_of_service", "aircraft_out_of_position", "station_equipment"}


def _raw(entity_id: str | None) -> str | None:
    return entity_id.split(":", 1)[-1] if entity_id else None


def _t(value) -> datetime | None:
    if value in (None, ""):
        return None
    dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _iso(t: datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _one(value) -> str | None:
    if isinstance(value, list):
        return value[0] if value else None
    return value


@dataclass
class Leg:
    dep: datetime
    arr: datetime
    origin: str
    dest: str


@dataclass
class Plane:
    id: str
    type: str
    spare: bool
    grounded: bool
    restricted: bool
    home: str
    legs: list[Leg] = field(default_factory=list)

    def free(self, start: datetime, end: datetime) -> bool:
        return not any(leg.dep < end and leg.arr > start for leg in self.legs)

    def before(self, t: datetime) -> Leg | None:
        return max((leg for leg in self.legs if leg.arr <= t), key=lambda x: x.arr, default=None)

    def after(self, t: datetime) -> Leg | None:
        return min((leg for leg in self.legs if leg.dep >= t), key=lambda x: x.dep, default=None)


class DisruptionRecovery:
    def run(self, ctx: ComponentContext) -> ComponentResult:
        engine = ctx.open_engine()
        now = datetime.now(UTC)
        bases = {
            b.id: b for b in engine.select("entity.type == 'Base'", types=["Base"], limit=500).items
        }
        coords = {}
        for bid in bases:
            geom = engine.get_entity("Base", bid, fields=["spatial.geometry"]).spatial or {}
            g = geom.get("geometry") if isinstance(geom, dict) else geom
            if isinstance(g, str):
                g = json.loads(g)
            pt = g.get("coordinates") if isinstance(g, dict) else None
            if pt:
                coords[bid] = (pt[0], pt[1])

        def name(base_id: str | None) -> str:
            b = bases.get(base_id or "")
            return str(b.identity.get("name")) if b else (_raw(base_id) or "?")

        def ferry_hours(a: str, b: str, plane_type: str) -> float:
            if a not in coords or b not in coords:
                return 2.0
            (lon1, lat1), (lon2, lat2) = (
                map(math.radians, coords[a]),
                map(math.radians, coords[b]),
            )
            h = (
                math.sin((lat2 - lat1) / 2) ** 2
                + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
            )
            km = 6371 * 2 * math.asin(math.sqrt(h))
            return 0.35 + km / SPEED_KMH.get(plane_type, DEFAULT_SPEED)

        planes: dict[str, Plane] = {}
        for a in engine.select(
            "entity.type == 'Aircraft'",
            types=["Aircraft"],
            project={
                "avail": "derived(entity, 'availability')",
                "home": "related(entity, 'home_base')",
            },
            limit=500,
        ).items:
            c = a.computed or {}
            planes[a.id] = Plane(
                id=a.id,
                type=str(a.identity.get("aircraft_type")),
                spare=a.identity.get("role") == "spare",
                grounded=c.get("avail") == "grounded",
                restricted=c.get("avail") == "restricted",
                home=_one(c.get("home")) or "",
            )

        lo, hi = _iso(now - timedelta(hours=12)), _iso(now + HORIZON)
        flights = engine.select(
            f"entity.type == 'Flight' && entity.identity.arrival >= '{lo}'"
            f" && entity.identity.departure <= '{hi}'",
            types=["Flight"],
            project={
                "ac": "related(entity, 'aircraft')",
                "o": "related(entity, 'origin')",
                "d": "related(entity, 'destination')",
                "at": "related(entity, 'aircraft_at')",
                "crew": "related(entity, 'crew')",
            },
            limit=20000,
        ).items

        crew = {
            m.id: m
            for m in engine.select(
                "entity.type == 'CrewMember'",
                types=["CrewMember"],
                project={"base": "related(entity, 'base')"},
                limit=5000,
            ).items
        }
        busy: dict[str, list[tuple[datetime, datetime]]] = {m: [] for m in crew}

        at_risk = []
        for f in flights:
            c = f.computed or {}
            dep, arr = _t(f.identity.get("departure")), _t(f.identity.get("arrival"))
            ac, o, d = _one(c.get("ac")), _one(c.get("o")), _one(c.get("d"))
            if not (dep and arr and ac and o and d):
                continue
            for m in c.get("crew") or []:
                busy.setdefault(m, []).append((dep, arr))
            status, risk = f.state.get("status"), f.state.get("risk")
            if status == "at_risk":
                at_risk.append((dep, arr, o, d, ac, f, c))
            if status in ("scheduled", "airborne") or risk == "crew_unavailable":
                if ac in planes:
                    planes[ac].legs.append(Leg(dep, arr, o, d))

        def unavailable(member, t: datetime) -> bool:
            a = _t(member.identity.get("unavailable_from"))
            b = _t(member.identity.get("unavailable_until"))
            return bool(a and b and a <= t < b)

        rows = []
        planned_at = _iso(now)
        for dep, arr, o, d, ac, f, c in sorted(at_risk, key=lambda x: x[0]):
            risk = f.state.get("risk")
            own = planes.get(ac)
            row = {
                "id": _raw(f.id),
                "flight_id": _raw(f.id),
                "planned_at": planned_at,
                "kind": "none",
                "aircraft_id": None,
                "crew_id": None,
                "replaces_crew_id": None,
                "ferry_from_id": None,
                "summary": None,
            }
            if risk in AIRCRAFT_RISKS and own is not None:
                options = []
                for p in planes.values():
                    if p.type != own.type or p.grounded or not p.free(dep - TURN, arr + TURN):
                        continue
                    if p.id == own.id and risk != "aircraft_out_of_position":
                        continue
                    if p.restricted and p.id != own.id:
                        continue  # flying with a deferred item: not a replacement
                    prev = p.before(dep)
                    if p.id == own.id:
                        pos = _one(c.get("at")) or p.home
                    else:
                        pos = prev.dest if prev else p.home
                    nxt = p.after(arr)
                    if nxt is not None and nxt.origin != d and p.id != own.id:
                        continue  # would break its own rotation
                    ferry = None
                    if pos != o:
                        hours = timedelta(hours=ferry_hours(pos, o, p.type))
                        start = dep - TURN - hours
                        ready = (prev.arr + TURN) if prev else now
                        if start < max(ready, now) or not p.free(start, dep):
                            continue
                        ferry = Leg(start, start + hours, pos, o)
                    rank = (ferry is not None, p.id != own.id and not p.spare, p.id)
                    options.append((rank, p, ferry, pos))
                if options:
                    _, p, ferry, pos = min(options, key=lambda x: x[0])
                    if ferry:
                        p.legs.append(ferry)
                    p.legs.append(Leg(dep, arr, o, d))
                    reg = _raw(p.id)
                    row.update(kind="aircraft", aircraft_id=reg)
                    if p.id == own.id:
                        row.update(ferry_from_id=_raw(pos))
                        row["summary"] = f"Ferry {reg} from {name(pos)} to {name(o)} first"
                    elif ferry:
                        row.update(ferry_from_id=_raw(pos))
                        row["summary"] = (
                            f"Swap to {reg}{', the spare' if p.spare else ''}: "
                            f"ferry it from {name(pos)} first"
                        )
                    else:
                        row["summary"] = (
                            f"Swap to {reg}{', the spare' if p.spare else ''}: "
                            f"free, and at {name(o)}"
                        )
                else:
                    row["summary"] = (
                        f"No {own.type} is free to reach {name(o)} in time: "
                        f"delay or cancel, or wait for {_raw(own.id)}"
                    )
            elif risk == "crew_unavailable":
                out = [m for m in c.get("crew") or [] if m in crew and unavailable(crew[m], dep)]
                for m in out[:1]:
                    gone = crew[m]
                    role = gone.identity.get("role")
                    rating = gone.identity.get("type_rating")
                    base = _one((gone.computed or {}).get("base"))
                    options = []
                    for cid, cand in crew.items():
                        cc = cand.computed or {}
                        if cid == m or cand.identity.get("role") != role:
                            continue
                        if cand.identity.get("type_rating") != rating:
                            continue
                        if _one(cc.get("base")) != base or unavailable(cand, dep):
                            continue
                        if any(s < arr and e > dep for s, e in busy.get(cid, [])):
                            continue
                        standby = cand.state.get("status") == "standby"
                        options.append(((not standby, cid), cid, cand, standby))
                    if options:
                        _, cid, cand, standby = min(options, key=lambda x: x[0])
                        busy.setdefault(cid, []).append((dep, arr))
                        row.update(kind="crew", crew_id=_raw(cid), replaces_crew_id=_raw(m))
                        who = "standby" if standby else "off-duty"
                        row["summary"] = (
                            f"Call in {cand.identity.get('name')} "
                            f"({who} {str(role).replace('_', ' ')})"
                        )
                    else:
                        row["summary"] = (
                            f"No {str(role).replace('_', ' ')} rated on {rating} is free "
                            f"at {name(base)}"
                        )
            if row["summary"]:
                rows.append(row)

        writer = ctx.output("recovery")
        writer.write(rows)
        n = writer.commit()
        return ComponentResult(
            run_id=ctx.job.run_id, status="completed", output_store="recovery", rows_written=n
        )
