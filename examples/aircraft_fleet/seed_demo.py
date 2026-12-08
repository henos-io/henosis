#!/usr/bin/env python
"""Builds the aircraft_fleet demo's stand-in source systems:

  - data/mro.db (SQLite): the maintenance and operations system: bases,
    aircraft, their systems and serialised components, defects, flights,
    planned checks and downtime;
  - components/work_orders.parquet: work-order history with costs, owned by
    the work_order_dispatch component;
  - data/documents/models/aircraft.glb: the 3D model defects are pinned to.

Times are relative to when the seed runs. Flights run from 90 days ago to 14
days ahead, and SQLite views read the clock at query time, so aircraft move
along their routes and flights land while the demo is open. Re-seed to move
the window.

Eight aircraft carry a fixed story (grounded for a part, under repair, in a
C-check, flying with deferred items, past a deferral limit, a bird strike,
degraded but available, an engine near overhaul); the rest are healthy with
minor findings. The availability_assessment action then works out each
aircraft's status from the tree, without being told the story.

Re-run freely: data/ and the component stores are rebuilt from scratch.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import re
import shutil
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import duckdb

from henosis.cli.progress import phase

if TYPE_CHECKING:
    from henosis.engine.engine import HenosisEngine

HERE = Path(__file__).parent
DATA_DIR = HERE / "data"
COMPONENTS_DIR = HERE / "components"
HISTORY_DAYS = 90
AHEAD_DAYS = 14
LOCAL = timedelta(hours=10, minutes=30)  # Adelaide summer time
LABOUR_RATE = 145.0  # AUD/h

BASES = [
    ("YPAD", "Adelaide", "maintenance_base", 138.531, -34.945),
    ("YMTG", "Mount Gambier", "line_station", 140.785, -37.745),
    ("YPLC", "Port Lincoln", "line_station", 135.880, -34.605),
    ("YWHA", "Whyalla", "outstation", 137.514, -33.059),
    ("YKSC", "Kingscote", "outstation", 137.521, -35.714),
    ("YCDU", "Ceduna", "outstation", 133.710, -32.131),
    ("YBHI", "Broken Hill", "outstation", 141.472, -32.001),
    ("YMIA", "Mildura", "outstation", 142.086, -34.229),
    ("YCBP", "Coober Pedy", "outstation", 134.721, -29.040),
    ("YMML", "Melbourne", "line_station", 144.843, -37.673),
    ("YSSY", "Sydney", "line_station", 151.177, -33.946),
    ("YBBN", "Brisbane", "line_station", 153.117, -27.384),
    ("YPPH", "Perth", "line_station", 115.967, -31.940),
]
SPOKES = ["YMTG", "YPLC", "YWHA", "YKSC", "YCDU", "YBHI", "YMIA", "YCBP"]
# Interstate airports the jets fly to from Adelaide.
TRUNK = ["YMML", "YSSY", "YBBN", "YPPH"]

# (ATA chapter, system, components, required serviceable, dispatch rule, restriction)
SYSTEMS = [
    (
        21,
        "Air conditioning",
        ["Air conditioning pack 1", "Air conditioning pack 2"],
        1,
        "go_if",
        "Single pack: maximum FL170",
    ),
    (
        22,
        "Autoflight",
        ["Autopilot computer"],
        1,
        "go_if",
        "Autopilot inoperative: day only, maximum four sectors",
    ),
    (23, "Communications", ["VHF radio 1", "VHF radio 2"], 1, "no_go", None),
    (
        24,
        "Electrical power",
        ["DC generator 1", "DC generator 2", "Main battery"],
        3,
        "no_go",
        None,
    ),
    (
        27,
        "Flight controls",
        ["Aileron actuator", "Elevator actuator", "Rudder actuator", "Pitch trim actuator"],
        4,
        "no_go",
        None,
    ),
    (28, "Fuel", ["Fuel boost pump L", "Fuel boost pump R"], 2, "no_go", None),
    (
        29,
        "Hydraulic power",
        ["Hydraulic pump 1", "Hydraulic pump 2", "Standby hydraulic pump"],
        3,
        "no_go",
        None,
    ),
    (
        30,
        "Ice and rain protection",
        ["Wing de-ice boots", "Propeller de-ice", "Windshield heat"],
        3,
        "go_if",
        "No flight into known or forecast icing",
    ),
    (
        32,
        "Landing gear",
        ["Main gear L", "Main gear R", "Nose gear", "Nose steering actuator"],
        4,
        "no_go",
        None,
    ),
    (
        34,
        "Navigation",
        ["GPS receiver 1", "GPS receiver 2", "Air data computer 1", "Air data computer 2"],
        3,
        "no_go",
        None,
    ),
    (
        34,
        "Weather radar",
        ["Weather radar"],
        1,
        "go_if",
        "Day only; keep clear of forecast thunderstorms",
    ),
    (
        49,
        "Auxiliary power",
        ["Auxiliary power unit"],
        1,
        "go_if",
        "Ground power and air start needed at every stop",
    ),
    (
        53,
        "Structure",
        [
            "Fuselage structure",
            "Left wing structure",
            "Right wing structure",
            "Empennage structure",
        ],
        4,
        "no_go",
        None,
    ),
    (61, "Propellers", ["Propeller 1", "Propeller 2"], 2, "no_go", None),
    (72, "Engines", ["Engine 1", "Engine 2"], 2, "no_go", None),
]

JET_SYSTEMS = [
    (
        21,
        "Air conditioning",
        ["Air conditioning pack 1", "Air conditioning pack 2"],
        1,
        "go_if",
        "Single pack: maximum FL250",
    ),
    (21, "Pressurisation", ["Pressurisation controller"], 1, "no_go", None),
    (22, "Autoflight", ["Autopilot computer", "Flight management computer"], 2, "no_go", None),
    (23, "Communications", ["VHF radio 1", "VHF radio 2"], 1, "no_go", None),
    (
        24,
        "Electrical power",
        ["Integrated drive generator 1", "Integrated drive generator 2", "Main battery"],
        2,
        "go_if",
        "One generator: APU generator must run",
    ),
    (
        27,
        "Flight controls",
        [
            "Aileron actuator",
            "Spoiler actuator",
            "Elevator actuator",
            "Rudder actuator",
            "Stabiliser trim actuator",
        ],
        5,
        "no_go",
        None,
    ),
    (28, "Fuel", ["Fuel boost pump L", "Fuel boost pump R"], 2, "no_go", None),
    (
        29,
        "Hydraulic power",
        ["Hydraulic pump A", "Hydraulic pump B", "Standby hydraulic pump"],
        3,
        "no_go",
        None,
    ),
    (
        30,
        "Ice and rain protection",
        ["Engine anti-ice valve", "Wing anti-ice valve", "Windshield heat"],
        3,
        "go_if",
        "No flight into known or forecast icing",
    ),
    (
        32,
        "Landing gear",
        ["Main gear L", "Main gear R", "Nose gear", "Nose steering actuator"],
        4,
        "no_go",
        None,
    ),
    (
        34,
        "Navigation",
        ["GPS receiver 1", "GPS receiver 2", "Air data computer 1", "Air data computer 2"],
        3,
        "no_go",
        None,
    ),
    (
        34,
        "Weather radar",
        ["Weather radar"],
        1,
        "go_if",
        "Day only; keep clear of forecast thunderstorms",
    ),
    (
        36,
        "Pneumatic",
        ["Bleed air valve 1", "Bleed air valve 2"],
        1,
        "go_if",
        "Single bleed: maximum FL250",
    ),
    (
        49,
        "Auxiliary power",
        ["Auxiliary power unit"],
        1,
        "go_if",
        "Ground power and air start needed at every stop",
    ),
    (
        53,
        "Structure",
        [
            "Fuselage structure",
            "Left wing structure",
            "Right wing structure",
            "Empennage structure",
        ],
        4,
        "no_go",
        None,
    ),
    (72, "Engines", ["Engine 1", "Engine 2"], 2, "no_go", None),
    (
        78,
        "Thrust reversers",
        ["Thrust reverser 1", "Thrust reverser 2"],
        1,
        "go_if",
        "One reverser locked out: dry runways only",
    ),
]

ZONE_OF = {
    "Air conditioning pack 1": "fuselage",
    "Air conditioning pack 2": "fuselage",
    "Autopilot computer": "nose",
    "VHF radio 1": "nose",
    "VHF radio 2": "nose",
    "DC generator 1": "left_engine",
    "DC generator 2": "right_engine",
    "Main battery": "nose",
    "Aileron actuator": "right_wing",
    "Elevator actuator": "tail",
    "Rudder actuator": "tail",
    "Pitch trim actuator": "tail",
    "Fuel boost pump L": "left_wing",
    "Fuel boost pump R": "right_wing",
    "Hydraulic pump 1": "left_engine",
    "Hydraulic pump 2": "right_engine",
    "Standby hydraulic pump": "fuselage",
    "Wing de-ice boots": "left_wing",
    "Propeller de-ice": "right_engine",
    "Windshield heat": "nose",
    "Main gear L": "landing_gear",
    "Main gear R": "landing_gear",
    "Nose gear": "landing_gear",
    "Nose steering actuator": "landing_gear",
    "GPS receiver 1": "fuselage",
    "GPS receiver 2": "fuselage",
    "Air data computer 1": "nose",
    "Air data computer 2": "nose",
    "Weather radar": "nose",
    "Auxiliary power unit": "tail",
    "Fuselage structure": "fuselage",
    "Left wing structure": "left_wing",
    "Right wing structure": "right_wing",
    "Empennage structure": "tail",
    "Propeller 1": "left_engine",
    "Propeller 2": "right_engine",
    "Engine 1": "left_engine",
    "Engine 2": "right_engine",
}
JET_LIFE_LIMIT = {
    "Engine 1": 20000.0,
    "Engine 2": 20000.0,
    "Main gear L": 30000.0,
    "Main gear R": 30000.0,
    "Nose gear": 30000.0,
}
LIFE_LIMIT = {
    "Engine 1": 6000.0,
    "Engine 2": 6000.0,
    "Propeller 1": 8000.0,
    "Propeller 2": 8000.0,
    "Main gear L": 20000.0,
    "Main gear R": 20000.0,
    "Nose gear": 20000.0,
}
ZONE_OF.update(
    {
        "Flight management computer": "nose",
        "Integrated drive generator 1": "left_engine",
        "Integrated drive generator 2": "right_engine",
        "Spoiler actuator": "right_wing",
        "Stabiliser trim actuator": "tail",
        "Hydraulic pump A": "left_engine",
        "Hydraulic pump B": "right_engine",
        "Engine anti-ice valve": "left_engine",
        "Wing anti-ice valve": "right_wing",
        "Bleed air valve 1": "left_engine",
        "Bleed air valve 2": "right_engine",
        "Pressurisation controller": "tail",
        "Thrust reverser 1": "left_engine",
        "Thrust reverser 2": "right_engine",
    }
)
STRUCTURE = {
    "Fuselage structure",
    "Left wing structure",
    "Right wing structure",
    "Empennage structure",
}
ZONE_LABEL = {
    "nose": "nose",
    "fuselage": "fuselage",
    "tail": "tail",
    "left_wing": "left wing",
    "right_wing": "right wing",
    "left_engine": "left nacelle",
    "right_engine": "right nacelle",
    "landing_gear": "landing gear",
}

# Three delivery batches, each registered in its own series.
REGISTRATIONS = [
    "Q-FVB",
    "Q-SWK",
    "Q-FNQ",
    "Q-SWP",
    "Q-FVH",
    "Q-SWL",
    "Q-FNW",
    "Q-SWR",
    "Q-FVE",
    "Q-SWU",
    "Q-FNU",
    "Q-FVO",
    "Q-SWX",
    "Q-SWZ",
]
BATCH_YEAR = {"Q-FN": 2012, "Q-FV": 2015, "Q-SW": 2018, "Q-KJ": 2016}
# The narrowbody jets on the interstate routes; the last is their spare.
JETS = ["Q-KJA", "Q-KJB", "Q-KJC", "Q-KJD", "Q-KJE", "Q-KJF"]
REGISTRATIONS += JETS
# The operational spare: kept off the schedule from today to cover a grounded aircraft.
SPARE = "Q-FVO"
SPARES = {SPARE, "Q-KJF"}
# Stations with a ground power unit; an aircraft with its APU deferred can only start engines there.
GROUND_POWER = {"YPAD", "YMTG", "YPLC", "YMIA", *TRUNK}
# Deferred items that put a requirement on the departure station.
STATION_REQUIREMENTS = [
    ("Auxiliary power unit", "ground_power", "APU inoperative, needs ground power to start"),
]
# Minimum crews: two pilots, and one cabin crew per 50 seats.
CREW_ROLES = ["captain", "first_officer", "cabin_crew"]
JET_CREW_ROLES = ["captain", "first_officer"] + ["cabin_crew"] * 4
GIVEN = [
    "Alex",
    "Sam",
    "Jordan",
    "Priya",
    "Mei",
    "Tom",
    "Hannah",
    "Luca",
    "Aisha",
    "Ben",
    "Chloe",
    "Dev",
    "Ella",
    "Finn",
    "Grace",
    "Hugo",
    "Isla",
    "Jack",
    "Kiara",
    "Liam",
    "Maya",
    "Noah",
    "Olivia",
    "Raj",
    "Sofia",
    "Tariq",
    "Uma",
    "Will",
    "Zara",
    "Nina",
    "Oscar",
    "Ruby",
]
FAMILY = [
    "Nguyen",
    "Smith",
    "Patel",
    "Kelly",
    "Rossi",
    "Chen",
    "Walker",
    "Singh",
    "Murphy",
    "Taylor",
    "Brown",
    "Wilson",
    "Martin",
    "Lee",
    "Harris",
    "Clarke",
    "Young",
    "Khan",
]

# The fixed stories, by registration. Times are hours relative to now.
STORIES = {
    "Q-FVB": dict(
        component="Hydraulic pump 2",
        type="leak",
        severity="critical",
        status="open",
        name="Hydraulic pump 2 leaking at case drain seal",
        found=-50,
        wo="awaiting_parts",
        part_eta=72,
        down="awaiting_parts",
        base="YPAD",
        back_in=80,
    ),
    "Q-SWK": dict(
        component="Nose steering actuator",
        type="leak",
        severity="critical",
        status="open",
        name="Nose steering actuator leak, fluid on nose gear leg",
        found=-10,
        wo="in_progress",
        down="maintenance",
        base="YMTG",
        home="YMTG",
        back_in=30,
    ),
    "Q-FNQ": dict(check=("c_check", -150, 190)),
    "Q-SWP": dict(
        component="Weather radar",
        type="inoperative",
        severity="warning",
        status="deferred",
        name="Weather radar inoperative, no returns on display",
        found=-96,
        category="C",
        deferred_until=144,
        wo="open",
    ),
    "Q-FVH": dict(
        component="Auxiliary power unit",
        type="inoperative",
        severity="warning",
        status="deferred",
        name="APU fails to start, starter-generator fault",
        found=-140,
        category="C",
        deferred_until=96,
        wo="awaiting_parts",
        part_eta=48,
    ),
    "Q-SWL": dict(
        component="Propeller de-ice",
        type="inoperative",
        severity="warning",
        status="deferred",
        name="No current to propeller 2 de-ice brushes",
        found=-96,
        category="B",
        deferred_until=-24,
        wo="awaiting_parts",
        part_eta=20,
        down="deferral_expired",
        down_at=-24,
        base="YPLC",
        home="YPLC",
        back_in=26,
    ),
    "Q-FNW": dict(
        component="Left wing structure",
        type="dent",
        severity="critical",
        status="open",
        name="Bird strike: dent in left wing leading edge beyond limits",
        found=-20,
        found_by="bird_strike",
        wo="in_progress",
        down="damage",
        base="YWHA",
        back_in=120,
    ),
    "Q-SWR": dict(
        component="VHF radio 2",
        type="inoperative",
        severity="warning",
        status="deferred",
        name="VHF radio 2 intermittent on transmit",
        found=-60,
        category="C",
        deferred_until=180,
        wo="open",
    ),
    "Q-FVE": dict(engine_hours=5770.0, engine_trend=("Engine 2", "itt_rise")),
    "Q-KJC": dict(
        component="Engine 2",
        type="dent",
        severity="critical",
        status="open",
        name="Bird strike: Engine 2 fan blade damage beyond borescope limits",
        found=-14,
        found_by="bird_strike",
        wo="awaiting_parts",
        part_eta=36,
        down="damage",
        base="YMML",
        back_in=48,
    ),
    "Q-KJE": dict(
        component="Air conditioning pack 1",
        type="inoperative",
        severity="warning",
        status="deferred",
        name="Pack 1 trips off in climb, pack overheat light",
        found=-30,
        category="C",
        deferred_until=200,
        wo="open",
    ),
    "Q-SWX": dict(engine_trend=("Engine 1", "vibration_step")),
    "Q-SWU": dict(planned_check=("a_check", 120, 140)),
    "Q-FNU": dict(planned_check=("c_check", 30 * 24, 44 * 24)),
}

FAULT_TYPES = {
    "leak": ["Hydraulic pump", "actuator", "Fuel boost pump", "Main gear", "Nose gear"],
    "inoperative": [
        "radio",
        "computer",
        "receiver",
        "Weather radar",
        "Windshield heat",
        "Propeller de-ice",
        "Auxiliary power unit",
        "Air conditioning",
        "DC generator",
    ],
    "wear": ["Engine", "Propeller", "Main gear", "Nose gear"],
    "delamination": ["Wing de-ice boots"],
}
PARTS_COST = {
    "Engine": (8000, 60000),
    "Propeller": (3000, 18000),
    "Auxiliary power unit": (4000, 25000),
    "Weather radar": (6000, 22000),
    "Hydraulic pump": (5000, 14000),
}


def _iso(t: datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _track_deg(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Heading from a to b along the straight lon/lat line the position view interpolates."""
    mid = math.radians((a[1] + b[1]) / 2)
    return round(math.degrees(math.atan2((b[0] - a[0]) * math.cos(mid), b[1] - a[1])) % 360, 1)


def _dist_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lon1, lat1, lon2, lat2 = map(math.radians, (*a, *b))
    h = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    )
    return 6371 * 2 * math.asin(math.sqrt(h))


def _point(x: float, y: float, z: float | None = None) -> str:
    coords = [round(x, 6), round(y, 6)] + ([round(z, 3)] if z is not None else [])
    return json.dumps({"type": "Point", "coordinates": coords})


def _flight_no(outstation: str, dest: str) -> str:
    """Odd numbers outbound from Adelaide, even numbers back; jets in the 600s."""
    back = 1 if dest == "YPAD" else 0
    if outstation in TRUNK:
        return f"HN {601 + TRUNK.index(outstation) * 10 + back}"
    return f"HN {301 + SPOKES.index(outstation) * 10 + back}"


def _profile(reg: str) -> dict:
    """Everything that differs by aircraft type."""
    import glb_gen
    import glb_jet

    if reg in JETS:
        return dict(
            type="737-800",
            seats=174,
            systems=JET_SYSTEMS,
            life=JET_LIFE_LIMIT,
            geo=glb_jet,
            crew=JET_CREW_ROLES,
            daily=9.0,
            routes=TRUNK,
            legs=2,
            speed=780,
            model="jet.glb",
        )
    return dict(
        type="TP-50",
        seats=50,
        systems=SYSTEMS,
        life=LIFE_LIMIT,
        geo=glb_gen,
        crew=CREW_ROLES,
        daily=7.5,
        routes=SPOKES,
        legs=3,
        speed=480,
        model="aircraft.glb",
    )


def _kind_of(component: str) -> str:
    for kind, words in FAULT_TYPES.items():
        if any(w in component for w in words):
            return kind
    return "inoperative"


def _parts_cost(rng: random.Random, component: str | None) -> float:
    for word, (lo, hi) in PARTS_COST.items():
        if component and word in component:
            return round(rng.uniform(lo, hi), -1)
    return round(rng.uniform(150, 4500), -1)


def _defect_name(kind: str, component: str | None, zone: str) -> str:
    where = ZONE_LABEL[zone]
    return {
        "leak": f"{component}: fluid leak at fitting",
        "inoperative": f"{component} inoperative",
        "wear": f"{component}: wear beyond limits",
        "delamination": f"{component} delaminated near the outboard end",
        "dent": f"Dent in {where} skin within limits"
        if component is None
        else f"Dent in {where} skin",
        "crack": f"Crack in {where} panel fastener hole",
        "corrosion": f"Corrosion on {where} panel",
        "chafing": f"Wiring chafing behind {where} access panel",
    }[kind]


ATA_OF = {part: ata for ata, _, parts, *_ in SYSTEMS + JET_SYSTEMS for part in parts}
FOUND_BY = {
    "pilot_report": "Crew reported",
    "daily_check": "During daily check, found",
    "scheduled_inspection": "During scheduled inspection, found",
    "trend_monitoring": "Engine trend monitoring shows",
    "bird_strike": "After a bird strike on approach, found",
}
SYMPTOMS = {
    "radio": ("intermittent on transmit, no side tone", "Replaced the radio (LRU)"),
    "computer": ("FAULT light on at power-up", "Replaced the computer (LRU)"),
    "receiver": ("no position output to the flight displays", "Replaced the receiver (LRU)"),
    "Weather radar": ("no returns on display in any mode", "Replaced the receiver-transmitter"),
    "Auxiliary power unit": (
        "fails to start, start aborts at 30% RPM",
        "Replaced the starter-generator",
    ),
    "Windshield heat": ("no heat on the side window", "Replaced the heat controller"),
    "de-ice": ("no current indication during the de-ice cycle", "Replaced the brush block"),
    "Air conditioning": ("pack trips off in the climb", "Replaced the pack temperature sensor"),
    "DC generator": ("GEN caution on, no output", "Replaced the generator control unit"),
}


def _defect_text(
    rng: random.Random, kind: str, part: str | None, zone: str, found_by: str, closed: bool
) -> tuple[str, str | None]:
    """A service-difficulty style write-up: what was found, against which limit, and the fix."""
    lead = FOUND_BY.get(found_by, "Found")
    ata = ATA_OF.get(part or "", 0)
    ref = f"{ata}-{rng.randint(10, 60)}-00" if ata else "51-10-00"
    where = ZONE_LABEL[zone]
    name = (part or where).lower()
    if kind == "leak":
        fluid = "fuel" if ata == 28 else "hydraulic fluid"
        fitting = rng.choice(
            ["case drain fitting", "pressure line B-nut", "rod end seal", "manifold union"]
        )
        drops = rng.randint(3, 9)
        text = (
            f"{lead} {fluid} weeping from the {name} {fitting}, about {drops} drops a minute. "
            f"Exceeds the AMM {ref} limit of 2 drops a minute."
        )
        fix = (
            f"Replaced the O-ring seal at the {fitting}. Leak check at system pressure, nil leaks."
        )
    elif kind == "inoperative":
        symptom, action = next(
            (v for k, v in SYMPTOMS.items() if part and k in part),
            ("fails its operational test", f"Replaced the {name}"),
        )
        text = f"{lead} {name} inoperative: {symptom}. Fault isolated per FIM {ref}."
        fix = f"{action}. BITE test and operational check satisfactory."
    elif kind == "wear":
        limit = rng.choice([0.5, 0.8, 1.2])
        text = (
            f"{lead} wear on the {name} beyond AMM {ref} limits: "
            f"{limit + rng.uniform(0.1, 0.4):.2f} mm against {limit:.2f} mm."
        )
        fix = "Replaced the worn part. Measurements within limits."
    elif kind == "delamination":
        text = f"{lead} {name} delaminated over {rng.randint(40, 150)} mm near the outboard end."
        fix = "Cold-bond repair per SRM. Inflation test satisfactory."
    elif kind == "dent":
        depth, dia = rng.uniform(0.4, 2.5), rng.randint(15, 80)
        text = (
            f"{lead} a dent in the {where} skin, {depth:.1f} mm deep and {dia} mm across. "
            "Assessed against SRM 51-10."
        )
        fix = "Within SRM limits; recorded on the dent and buckle chart."
    elif kind == "crack":
        text = f"{lead} a {rng.randint(2, 12)} mm crack from a fastener hole in the {where} panel."
        fix = "Stop-drilled and fitted a doubler per SRM. Eddy-current inspection clean."
    elif kind == "corrosion":
        text = f"{lead} surface corrosion over about {rng.randint(4, 40)} cm2 of the {where} panel."
        fix = "Removed the corrosion, applied inhibitor and primer per SRM 51-20."
    else:
        text = (
            f"{lead} a wiring loom chafing behind the {where} access panel; "
            "insulation worn, conductor not exposed."
        )
        fix = "Sleeved the insulation and re-clamped the loom with a spacer. Continuity check good."
    return text, fix if closed else None


# Engine condition trend monitoring: a daily stabilised cruise snapshot, corrected to standard day,
# as deviations from the engine's new baseline. Wear raises ITT and fuel flow slowly.
def _engine_trend(
    rng: random.Random, comp_id: int, hours: float, story: str | None, now: datetime
) -> list[dict]:
    wear = hours / LIFE_LIMIT["Engine 1"]
    itt0 = 3 + 14 * wear + rng.uniform(-2, 2)
    ff0 = 0.4 + 2.0 * wear + rng.uniform(-0.3, 0.3)
    vib0 = 0.22 + 0.12 * wear + rng.uniform(-0.04, 0.04)
    rows = []
    for d in range(HISTORY_DAYS, -1, -1):
        t = (now - timedelta(days=d)).replace(hour=2, minute=30, second=0, microsecond=0)
        if t > now:
            continue
        aged = (HISTORY_DAYS - d) / HISTORY_DAYS
        itt = itt0 + 1.5 * aged + rng.gauss(0, 0.9)
        ff = ff0 + 0.2 * aged + rng.gauss(0, 0.15)
        vib = vib0 + rng.gauss(0, 0.025)
        if story == "itt_rise" and d < 35:
            itt += (35 - d) * 0.18
            ff += (35 - d) * 0.03
        if story == "vibration_step" and d <= 12:
            vib += 0.38 if d > 10 else 0.1
        rows.append(
            {
                "component_id": comp_id,
                "t": _iso(t),
                "itt_deviation": round(itt, 1),
                "fuel_flow_deviation": round(ff, 2),
                "vibration": round(max(vib, 0.05), 3),
            }
        )
    return rows


# IATA delay codes by cause, and the usual length of each (minutes).
DELAYS = {
    "passenger": (["11", "15"], (5, 25), 0.3),
    "ground_handling": (["31", "32", "33"], (5, 30), 0.3),
    "crew": (["63"], (10, 45), 0.1),
    "weather": (["71", "73"], (10, 90), 0.15),
    "atc": (["81", "89"], (5, 40), 0.15),
}
PRIMARY_DELAY = 0.13
TECH_DELAY = 0.004


def build(now: datetime, rng: random.Random) -> dict[str, list[dict]]:

    base_xy = {b[0]: (b[3], b[4]) for b in BASES}
    tables: dict[str, list[dict]] = {
        k: []
        for k in (
            "bases",
            "aircraft",
            "aircraft_systems",
            "components",
            "defects",
            "flights",
            "checks",
            "downtime",
            "engine_trend",
            "crew_members",
            "flight_crew",
            "station_requirements",
        )
    }
    work_orders: list[dict] = []

    for icao, name, role, lon, lat in BASES:
        tables["bases"].append(
            {
                "id": icao,
                "name": name,
                "role": role,
                "lon": lon,
                "lat": lat,
                "geometry_json": _point(lon, lat),
                "ground_power": 1 if icao in GROUND_POWER else 0,
            }
        )
    for component, equipment, restriction in STATION_REQUIREMENTS:
        tables["station_requirements"].append(
            {"component_name": component, "equipment": equipment, "restriction": restriction}
        )

    # Crew: two crews per aircraft at its home base (alternate days), and a standby crew
    # per type in Adelaide.
    homes = {r: STORIES.get(r, {}).get("home", "YPAD") for r in REGISTRATIONS}
    crew_of: dict[tuple[str, int], list[tuple[str, str]]] = {}
    crew_no = 0

    def add_crew(role: str, base: str, rating: str, standby: bool = False) -> str:
        nonlocal crew_no
        crew_no += 1
        cid = f"C{1000 + crew_no}"
        tables["crew_members"].append(
            {
                "id": cid,
                "name": f"{GIVEN[crew_no * 7 % len(GIVEN)]} {FAMILY[crew_no * 5 % len(FAMILY)]}",
                "role": role,
                "type_rating": rating,
                "base_id": base,
                "standby": 1 if standby else 0,
                "unavailable_from": None,
                "unavailable_until": None,
                "reason": None,
            }
        )
        return cid

    for reg in REGISTRATIONS:
        for shift in (0, 1):
            prof = _profile(reg)
            crew_of[(reg, shift)] = [
                (r, add_crew(r, homes[reg], prof["type"])) for r in prof["crew"]
            ]
    for reg in (SPARE, JETS[0]):
        prof = _profile(reg)
        for role in dict.fromkeys(prof["crew"]):
            add_crew(role, "YPAD", prof["type"], standby=True)

    ids = {"defect": 0, "wo": 0, "flight": 0, "check": 0, "downtime": 0, "component": 0}

    def next_id(kind: str) -> int:
        ids[kind] += 1
        return ids[kind]

    def add_defect(
        reg,
        kind,
        name,
        zone,
        at,
        severity,
        status,
        component_id=None,
        anchor=None,
        found_by=None,
        category=None,
        deferred_until=None,
        part=None,
        text=None,
    ) -> int:
        d_id = next_id("defect")
        found_by = found_by or rng.choice(
            ["pilot_report", "daily_check", "daily_check", "scheduled_inspection"]
        )
        description, action = _defect_text(rng, kind, part, zone, found_by, status == "closed")
        ata = ATA_OF.get(part or "")
        if anchor is not None and kind not in ("dent", "crack", "corrosion"):
            x, y, z = (
                anchor[0] + rng.uniform(-0.15, 0.15),
                anchor[1] + rng.uniform(-0.1, 0.1),
                anchor[2] + rng.uniform(-0.15, 0.15),
            )
        else:
            x, y, z = _profile(reg)["geo"].surface_point(zone, rng)
        tables["defects"].append(
            {
                "id": d_id,
                "defect_no": f"DF-{24000 + d_id}",
                "name": name,
                "defect_type": kind,
                "zone": zone,
                "found_by": found_by,
                "occurred_at": _iso(at),
                "description": text[0] if text else description,
                "action_taken": (text[1] if text else action) if status == "closed" else None,
                "ata_chapter": ata or (51 if kind in ("dent", "crack", "corrosion") else None),
                "deferral_category": category,
                "mel_item": f"{ata}-{rng.randint(10, 59)}-{rng.randint(1, 4):02d}"
                if category in ("B", "C") and ata
                else None,
                "deferred_until": _iso(deferred_until) if deferred_until else None,
                "severity": severity,
                "status": status,
                "geometry_json": _point(x, y, z),
                "aircraft_id": reg,
                "component_id": component_id,
            }
        )
        return d_id

    def add_wo(
        reg,
        description,
        raised,
        status,
        priority,
        defect_id=None,
        subject=None,
        component=None,
        completed=None,
        labour_hours=None,
        part_eta=None,
    ):
        w = next_id("wo")
        hours = labour_hours if labour_hours is not None else round(rng.uniform(1.5, 28), 1)
        parts = _parts_cost(rng, component) if rng.random() < 0.75 or component else 0.0
        done = status == "completed"
        work_orders.append(
            {
                "id": str(w),
                "work_order": f"WO-{51000 + w}",
                "raised_at": _iso(raised),
                "completed_at": _iso(completed) if completed else None,
                "description": description,
                "labour_hours": hours if done else None,
                "labour_cost": round(hours * LABOUR_RATE, 2) if done else None,
                "parts_cost": parts if done else None,
                "total_cost": round(hours * LABOUR_RATE + parts, 2) if done else None,
                "part_eta": _iso(part_eta) if part_eta else None,
                "status": status,
                "priority": priority,
                "aircraft_id": reg,
                "defect_id": str(defect_id) if defect_id else None,
                "subject_id": subject
                or (f"defect:{defect_id}" if defect_id else f"aircraft:{reg}"),
            }
        )

    def add_downtime(reg, cause, start, end, base, expected_return=None, defect_id=None):
        d = next_id("downtime")
        tables["downtime"].append(
            {
                "id": d,
                "downtime_no": f"DT-{3000 + d}",
                "cause": cause,
                "started_at": _iso(start),
                "ended_at": _iso(end) if end else None,
                "expected_return": _iso(expected_return) if expected_return else None,
                "defect_id": defect_id,
                "aircraft_id": reg,
                "base_id": base,
            }
        )
        return (start, end or now + timedelta(days=AHEAD_DAYS + 1))

    for i, reg in enumerate(REGISTRATIONS):
        prof = _profile(reg)
        anchors = prof["geo"].ANCHORS
        story = STORIES.get(reg, {})
        home = story.get("home", "YPAD")
        batch = sorted(r for r in REGISTRATIONS if r[:4] == reg[:4]).index(reg)
        entered = datetime(BATCH_YEAR[reg[:4]] + batch // 2, 3 + (batch % 2) * 6, 1, tzinfo=UTC)
        # Serials rise with build date, about one a fortnight off the line.
        months = (entered.year - 2011) * 12 + entered.month
        msn = 1000 + months * 2 + rng.randint(-1, 1)
        tables["aircraft"].append(
            {
                "id": reg,
                "serial_number": str(msn),
                "aircraft_type": prof["type"],
                "seats": prof["seats"],
                "entered_service": entered.date().isoformat(),
                "planned_daily_hours": 0.0 if reg in SPARES else prof["daily"],
                "role": "spare" if reg in SPARES else "line",
                "home_base_id": home,
                "home_base_from": _iso(now - timedelta(days=60))
                if home != "YPAD"
                else entered.date().isoformat(),
                "stand": i % 6,
            }
        )
        years = (now - entered).days / 365.0
        by_name: dict[str, int] = {}
        for ata, sys_name, parts, required, rule, restriction in prof["systems"]:
            sid = f"{reg}-{ata}" + {"Weather radar": "-WX", "Pressurisation": "-P"}.get(
                sys_name, ""
            )
            tables["aircraft_systems"].append(
                {
                    "id": sid,
                    "aircraft_id": reg,
                    "name": sys_name,
                    "ata_chapter": ata,
                    "required_serviceable": required,
                    "dispatch_rule": rule,
                    "restriction": restriction,
                }
            )
            for part in parts:
                c = next_id("component")
                by_name[part] = c
                limit = prof["life"].get(part)
                hours = (
                    round(rng.uniform(0.15, 0.85) * limit, 0)
                    if limit
                    else round(years * 2600 * rng.uniform(0.3, 1), 0)
                )
                if part == "Engine 2" and story.get("engine_hours"):
                    hours = story["engine_hours"]
                x, y, z = anchors[part]
                tables["components"].append(
                    {
                        "id": c,
                        "system_id": sid,
                        "aircraft_id": reg,
                        "name": part,
                        "abbreviation": _abbreviation(part),
                        "part_number": f"{ata}-{sum(map(ord, part)) * 7 % 9000 + 1000}",
                        "serial_no": f"SN{70000 + c}",
                        "zone": ZONE_OF[part],
                        "installed_at": (now - timedelta(days=rng.randint(30, 2400)))
                        .date()
                        .isoformat(),
                        "hours_since_overhaul": hours,
                        "life_limit_hours": limit,
                        "condition": "serviceable",
                        "geometry_json": _point(x, y, z),
                    }
                )
                if part.startswith("Engine ") and reg not in JETS:
                    trend = story.get("engine_trend", (None, None))
                    tables["engine_trend"] += _engine_trend(
                        rng, c, hours, trend[1] if trend[0] == part else None, now
                    )
        components = {r["name"]: r for r in tables["components"] if r["aircraft_id"] == reg}

        blocked: list[tuple[datetime, datetime]] = []

        # History: unscheduled downtime and the defects behind it, plus routine findings.
        for _ in range(rng.randint(1, 3)):
            cause = rng.choices(["maintenance", "awaiting_parts", "damage"], [0.6, 0.3, 0.1])[0]
            start = (now - timedelta(days=rng.uniform(5, HISTORY_DAYS - 2))).replace(
                minute=0, second=0
            )
            hours = {"maintenance": (6, 36), "awaiting_parts": (30, 96), "damage": (48, 120)}[cause]
            end = start + timedelta(hours=rng.uniform(*hours))
            blocked.append(add_downtime(reg, cause, start, end, home))
            part = (
                rng.choice([p for p in components if p not in STRUCTURE])
                if cause != "damage"
                else rng.choice(sorted(STRUCTURE))
            )
            kind = "dent" if cause == "damage" else _kind_of(part)
            zone = ZONE_OF[part]
            d = add_defect(
                reg,
                kind,
                _defect_name(kind, part, zone)
                if cause != "damage"
                else f"Hail damage to {ZONE_LABEL[zone]} skin",
                zone,
                start,
                "critical",
                "closed",
                components[part]["id"],
                anchors[part],
                found_by="daily_check",
                part=part if cause != "damage" else None,
            )
            tables["downtime"][-1]["defect_id"] = d
            add_wo(
                reg,
                f"Rectify {part.lower()}",
                start,
                "completed",
                "urgent",
                d,
                component=part,
                completed=end,
                labour_hours=round((end - start).total_seconds() / 3600 * rng.uniform(0.3, 0.8), 1),
            )
        for _ in range(rng.randint(4, 9)):
            at = now - timedelta(days=rng.uniform(1, HISTORY_DAYS))
            if rng.random() < 0.6:
                part = rng.choice([p for p in components if p not in STRUCTURE])
                kind, zone = _kind_of(part), ZONE_OF[part]
                d = add_defect(
                    reg,
                    kind,
                    _defect_name(kind, part, zone),
                    zone,
                    at,
                    rng.choice(["warning", "info"]),
                    "closed",
                    components[part]["id"],
                    anchors[part],
                    part=part,
                )
            else:
                zone = rng.choice(list(ZONE_LABEL))
                kind = rng.choice(["dent", "corrosion", "chafing", "crack"])
                part = None
                d = add_defect(
                    reg, kind, _defect_name(kind, None, zone), zone, at, "info", "closed"
                )
            add_wo(
                reg,
                f"Rectify {_defect_name(kind, part, zone).lower()}",
                at,
                "completed",
                "routine",
                d,
                component=part,
                completed=at + timedelta(hours=rng.uniform(4, 60)),
            )
        # Minor findings still open or deferred: they don't affect availability.
        for _ in range(rng.randint(0, 2)):
            zone = rng.choice(list(ZONE_LABEL))
            kind = rng.choice(["dent", "corrosion", "chafing"])
            at = now - timedelta(days=rng.uniform(1, 20))
            deferred = rng.random() < 0.6
            d = add_defect(
                reg,
                kind,
                _defect_name(kind, None, zone),
                zone,
                at,
                "info",
                "deferred" if deferred else "open",
                category="D" if deferred else None,
                deferred_until=at + timedelta(days=120) if deferred else None,
            )
            add_wo(
                reg, f"Rectify {_defect_name(kind, None, zone).lower()}", at, "open", "routine", d
            )
        # Routine A-checks about every six weeks, overnight.
        day = now - timedelta(days=rng.uniform(10, 40))
        while day > now - timedelta(days=HISTORY_DAYS):
            start = day.replace(hour=11, minute=30, second=0, microsecond=0)  # 22:00 local
            c = next_id("check")
            tables["checks"].append(
                {
                    "id": c,
                    "check_no": f"CK-{800 + c}",
                    "check_type": "a_check",
                    "planned_start": _iso(start),
                    "planned_finish": _iso(start + timedelta(hours=9)),
                    "aircraft_id": reg,
                    "base_id": home,
                }
            )
            add_wo(
                reg,
                f"A-check CK-{800 + c}",
                start,
                "completed",
                "routine",
                subject=f"aircraft:{reg}",
                completed=start + timedelta(hours=9),
                labour_hours=round(rng.uniform(25, 45), 1),
            )
            day -= timedelta(days=rng.uniform(38, 50))

        # The story, if this aircraft has one.
        if "component" in story:
            part = story["component"]
            components[part]["condition"] = "unserviceable"
            found = now + timedelta(hours=story["found"])
            until = (
                now + timedelta(hours=story["deferred_until"])
                if "deferred_until" in story
                else None
            )
            d = add_defect(
                reg,
                story["type"],
                story["name"],
                ZONE_OF[part],
                found,
                story["severity"],
                story["status"],
                components[part]["id"],
                anchors[part],
                found_by=story.get("found_by"),
                category=story.get("category"),
                deferred_until=until,
                part=part,
            )
            add_wo(
                reg,
                f"Rectify {story['name'][0].lower()}{story['name'][1:]}",
                found + timedelta(hours=1),
                story["wo"],
                "urgent" if story["severity"] == "critical" else "elevated",
                d,
                component=part,
                part_eta=now + timedelta(hours=story["part_eta"]) if "part_eta" in story else None,
            )
            if "down" in story:
                start = now + timedelta(hours=story.get("down_at", story["found"]))
                back = now + timedelta(hours=story["back_in"])
                add_downtime(reg, story["down"], start, None, story["base"], back, defect_id=d)
                # Past flights were cancelled; future ones stay planned, so they are at risk.
                blocked.append((start, now))
        if "engine_trend" in story:
            engine, trend = story["engine_trend"]
            comp = components[engine]
            if trend == "itt_rise":
                at = now - timedelta(days=4)
                d = add_defect(
                    reg,
                    "wear",
                    f"{engine}: ITT deviation trending to the limit",
                    ZONE_OF[engine],
                    at,
                    "warning",
                    "open",
                    comp["id"],
                    anchors[engine],
                    found_by="trend_monitoring",
                    part=engine,
                    text=(
                        f"Engine trend monitoring shows {engine.lower()} ITT deviation up about 6 "
                        "degC in five weeks, with fuel flow rising, and nearing the 25 degC "
                        "alert limit. Consistent with hot section deterioration.",
                        None,
                    ),
                )
                add_wo(
                    reg,
                    f"{engine}: borescope hot section, plan removal at next check",
                    at + timedelta(hours=2),
                    "open",
                    "elevated",
                    d,
                    component=engine,
                )
            elif trend == "vibration_step":
                at = now - timedelta(days=12)
                d = add_defect(
                    reg,
                    "wear",
                    f"{engine}: vibration step change",
                    ZONE_OF[engine],
                    at,
                    "warning",
                    "closed",
                    comp["id"],
                    anchors[engine],
                    found_by="trend_monitoring",
                    part=engine,
                    text=(
                        f"Engine trend monitoring shows a step rise of about 0.38 in/s in "
                        f"{engine.lower()} vibration after the morning sector. Crew reported "
                        "a possible bird ingestion on climb.",
                        "Borescope of the compressor and turbine: no damage found. Propeller "
                        "dynamic balance carried out. Vibration back to 0.1 in/s above baseline.",
                    ),
                )
                add_wo(
                    reg,
                    f"{engine}: borescope and propeller dynamic balance",
                    at,
                    "completed",
                    "urgent",
                    d,
                    component=engine,
                    completed=at + timedelta(hours=30),
                    labour_hours=14.0,
                )
        if "check" in story:
            kind, start_h, end_h = story["check"]
            start, end = now + timedelta(hours=start_h), now + timedelta(hours=end_h)
            c = next_id("check")
            tables["checks"].append(
                {
                    "id": c,
                    "check_no": f"CK-{800 + c}",
                    "check_type": kind,
                    "planned_start": _iso(start),
                    "planned_finish": _iso(end),
                    "aircraft_id": reg,
                    "base_id": "YPAD",
                }
            )
            blocked.append(add_downtime(reg, "scheduled_check", start, end, "YPAD"))
            add_wo(
                reg,
                f"{kind.replace('_', ' ').capitalize()} CK-{800 + c}",
                start,
                "in_progress",
                "routine",
                subject=f"aircraft:{reg}",
            )
        if "planned_check" in story:
            kind, start_h, end_h = story["planned_check"]
            start = (now + timedelta(hours=start_h)).replace(minute=30, second=0, microsecond=0)
            c = next_id("check")
            tables["checks"].append(
                {
                    "id": c,
                    "check_no": f"CK-{800 + c}",
                    "check_type": kind,
                    "planned_start": _iso(start),
                    "planned_finish": _iso(now + timedelta(hours=end_h)),
                    "aircraft_id": reg,
                    "base_id": "YPAD",
                }
            )

        # Flights: three round trips a day from home, skipping days the aircraft was down.
        # Past departures carry IATA-coded delays; a late arrival delays the next leg (code 93),
        # and a defect found shortly before a departure makes it a technical delay (code 41).
        tech_at = sorted(
            _parse(d["occurred_at"])
            for d in tables["defects"]
            if d["aircraft_id"] == reg
            and d["severity"] != "info"
            and d["found_by"] in ("pilot_report", "daily_check", "trend_monitoring")
        )
        first_day = (now + LOCAL).date() - timedelta(days=HISTORY_DAYS)
        for n in range(HISTORY_DAYS + AHEAD_DAYS + 1):
            local_day = first_day + timedelta(days=n)
            t = (
                datetime(local_day.year, local_day.month, local_day.day, 6, 0, tzinfo=UTC)
                - LOCAL
                + timedelta(minutes=i * 11)
            )
            if reg in SPARES and local_day >= (now + LOCAL).date():
                continue
            # Keyed on the series letters under their original prefix, so the bookings (and the
            # figures the README and website quote) match the data before the fictional rename.
            day_rng = random.Random(f"VH-{reg[2:]}-{local_day}")
            if home == "YPAD":
                spokes = day_rng.sample(prof["routes"], prof["legs"])
            else:
                spokes = ["YPAD"] * 3
            sched = t
            ready_at = t
            for spoke in spokes:
                for origin, dest in ((home, spoke), (spoke, home)):
                    block = 0.35 + _dist_km(base_xy[origin], base_xy[dest]) / prof["speed"]
                    own, cause, code = 0, None, None
                    if sched <= now:
                        tech = next(
                            (x for x in tech_at if sched - timedelta(hours=3) <= x <= sched), None
                        )
                        if tech is not None or day_rng.random() < TECH_DELAY:
                            if tech is not None:
                                tech_at.remove(tech)
                            own, cause, code = (
                                day_rng.randint(20, 150),
                                "technical",
                                day_rng.choice(["41", "43"]),
                            )
                        elif day_rng.random() < PRIMARY_DELAY:
                            cause = day_rng.choices(list(DELAYS), [v[2] for v in DELAYS.values()])[
                                0
                            ]
                            codes, (lo, hi), _ = DELAYS[cause]
                            own, code = (
                                round(day_rng.triangular(lo, hi, lo + 3)),
                                day_rng.choice(codes),
                            )
                    knock = max(0, round((ready_at - sched).total_seconds() / 60))
                    dep = max(sched, ready_at) + timedelta(minutes=own)
                    delay = round((dep - sched).total_seconds() / 60)
                    if knock > own:
                        cause, code = "reactionary", "93"
                    if delay < 5:
                        delay, cause, code = 0, None, None
                    arr = dep + timedelta(hours=block)
                    if any(s < arr and e > dep for s, e in blocked):
                        sched = sched + timedelta(hours=block, minutes=40)
                        continue
                    booked = round(prof["seats"] * day_rng.uniform(0.55, 0.96))
                    share = (0.12, 0.32) if dest == "YPAD" else (0.0, 0.06)
                    f = next_id("flight")
                    for role, cid in crew_of[(reg, n % 2)]:
                        tables["flight_crew"].append({"flight_id": f, "crew_id": cid, "role": role})
                    tables["flights"].append(
                        {
                            "id": f,
                            "flight_no": _flight_no(spoke if spoke != "YPAD" else home, dest),
                            "scheduled_departure": _iso(sched),
                            "departure": _iso(dep),
                            "arrival": _iso(arr),
                            "delay_minutes": delay,
                            "delay_code": code,
                            "delay_cause": cause,
                            "passengers": booked,
                            "connecting_passengers": round(booked * day_rng.uniform(*share)),
                            "block_hours": round(block, 2),
                            "track_deg": _track_deg(base_xy[origin], base_xy[dest]),
                            "ground_speed_kt": round(
                                _dist_km(base_xy[origin], base_xy[dest]) / block / 1.852
                            ),
                            "aircraft_id": reg,
                            "origin_id": origin,
                            "destination_id": dest,
                            "geometry_json": json.dumps(
                                {
                                    "type": "LineString",
                                    "coordinates": [list(base_xy[origin]), list(base_xy[dest])],
                                }
                            ),
                        }
                    )
                    sched = sched + timedelta(hours=block, minutes=40)
                    ready_at = arr + timedelta(minutes=25)

    # One first officer goes sick this morning and a cabin crew member starts leave in two days.
    def first_future(reg: str) -> int:
        return min(
            f["id"]
            for f in tables["flights"]
            if f["aircraft_id"] == reg and _parse(f["departure"]) > now + timedelta(hours=2)
        )

    for reg, role, start, end, reason in [
        ("Q-SWR", "first_officer", -6, 30, "sick"),
        ("Q-SWX", "cabin_crew", 44, 116, "leave"),
    ]:
        flight = first_future(reg) if start < 0 else None
        if flight is None:
            flight = min(
                f["id"]
                for f in tables["flights"]
                if f["aircraft_id"] == reg
                and _parse(f["departure"]) > now + timedelta(hours=start + 1)
            )
        cid = next(
            c["crew_id"]
            for c in tables["flight_crew"]
            if c["flight_id"] == flight and c["role"] == role
        )
        member = next(m for m in tables["crew_members"] if m["id"] == cid)
        member.update(
            unavailable_from=_iso(now + timedelta(hours=start)),
            unavailable_until=_iso(now + timedelta(hours=end)),
            reason=reason,
        )

    return {**tables, "_work_orders": work_orders}


VIEWS = """
CREATE TABLE demo_clock (offset_minutes INTEGER NOT NULL);
INSERT INTO demo_clock VALUES (0);
CREATE VIEW clock AS
SELECT strftime('%Y-%m-%dT%H:%M:%SZ', 'now',
                (SELECT offset_minutes FROM demo_clock) || ' minutes') AS now,
       strftime('%Y-%m-%dT%H:%M:%SZ', 'now',
                (SELECT offset_minutes FROM demo_clock) || ' minutes', '-90 days') AS since_90d;

CREATE INDEX downtime_aircraft ON downtime (aircraft_id);
CREATE INDEX flights_aircraft ON flights (aircraft_id, departure);
CREATE INDEX flights_arrival ON flights (aircraft_id, arrival);
CREATE INDEX defects_aircraft ON defects (aircraft_id, status);
CREATE INDEX components_id ON components (id);
CREATE INDEX crew_id ON crew_members (id);
CREATE INDEX flight_crew_flight ON flight_crew (flight_id);
CREATE INDEX flight_crew_crew ON flight_crew (crew_id);

-- Unplanned downtime, open until the aircraft is expected back.
CREATE VIEW out_of_service AS
SELECT id, aircraft_id, base_id, cause, defect_id, started_at,
       coalesce(ended_at, expected_return) AS until
FROM downtime WHERE cause != 'scheduled_check';

CREATE VIEW crew_live AS
SELECT m.id, m.name, m.role, m.type_rating, m.base_id, m.unavailable_from, m.unavailable_until,
       CASE WHEN m.unavailable_from <= c.now AND c.now < m.unavailable_until THEN m.reason
            WHEN m.standby THEN 'standby' ELSE 'available' END AS status
FROM crew_members m, clock c;

-- Each upcoming flight is checked for its aircraft (in service, and at the departure airport),
-- its crew and, for deferred items with a station requirement, the departure station.
CREATE VIEW flights_live AS
WITH c AS (SELECT now FROM clock),
ops AS (
  SELECT f.*, (SELECT o.id FROM out_of_service o
               WHERE o.aircraft_id = f.aircraft_id AND o.started_at <= f.departure
                 AND f.departure < o.until LIMIT 1) AS blocked_by_id
  FROM flights f),
flown AS (
  SELECT id, LAG(destination_id) OVER w AS prev_dest, LAG(arrival) OVER w AS prev_arr
  FROM ops WHERE blocked_by_id IS NULL
  WINDOW w AS (PARTITION BY aircraft_id ORDER BY departure)),
x AS (
  SELECT f.*, c.now AS now_,
    (SELECT o.until FROM out_of_service o WHERE o.id = f.blocked_by_id) AS aircraft_back_at,
    CASE WHEN f.departure > c.now AND f.blocked_by_id IS NULL THEN coalesce(
      (SELECT d.base_id FROM downtime d
       WHERE d.aircraft_id = f.aircraft_id
         AND coalesce(d.ended_at, d.expected_return) <= f.departure
         AND coalesce(d.ended_at, d.expected_return) > coalesce(fl.prev_arr, '')
       ORDER BY coalesce(d.ended_at, d.expected_return) DESC LIMIT 1),
      fl.prev_dest, a.home_base_id) END AS aircraft_at_id,
    CASE WHEN f.departure > c.now THEN
      (SELECT group_concat(m.name || ' (' || replace(m.role, '_', ' ') || ', ' || m.reason || ')',
                           ', ')
       FROM flight_crew fc JOIN crew_members m ON m.id = fc.crew_id
       WHERE fc.flight_id = f.id AND m.unavailable_from <= f.departure
         AND f.departure < m.unavailable_until) END AS crew_out,
    CASE WHEN f.departure > c.now AND NOT b.ground_power THEN
      (SELECT r.restriction FROM defects d JOIN components k ON k.id = d.component_id
       JOIN station_requirements r ON r.component_name = k.name AND r.equipment = 'ground_power'
       WHERE d.aircraft_id = f.aircraft_id AND d.status = 'deferred' LIMIT 1) END AS equipment_out,
    b.name AS origin_name
  FROM ops f CROSS JOIN c LEFT JOIN flown fl ON fl.id = f.id
  JOIN aircraft a ON a.id = f.aircraft_id JOIN bases b ON b.id = f.origin_id),
y AS (
  SELECT x.*, x.departure > x.now_ AND x.aircraft_at_id != x.origin_id AS misplaced FROM x)
SELECT y.*,
  CASE WHEN blocked_by_id IS NOT NULL
         THEN CASE WHEN departure > now_ THEN 'at_risk' ELSE 'cancelled' END
       WHEN departure > now_ AND (misplaced OR crew_out IS NOT NULL OR equipment_out IS NOT NULL)
         THEN 'at_risk'
       WHEN departure > now_ THEN 'scheduled'
       WHEN arrival > now_ THEN 'airborne' ELSE 'landed' END AS status,
  CASE WHEN blocked_by_id IS NOT NULL THEN 'aircraft_out_of_service'
       WHEN misplaced THEN 'aircraft_out_of_position'
       WHEN crew_out IS NOT NULL THEN 'crew_unavailable'
       WHEN equipment_out IS NOT NULL THEN 'station_equipment' END AS risk,
  nullif(trim(
    coalesce((SELECT y.aircraft_id || ' is out of service (' || replace(o.cause, '_', ' ') || ')'
                     || coalesce(': ' || d.name, '')
              FROM out_of_service o LEFT JOIN defects d ON d.id = o.defect_id
              WHERE o.id = y.blocked_by_id), '')
    || CASE WHEN misplaced THEN '; ' || y.aircraft_id || ' will be at '
            || (SELECT b2.name FROM bases b2 WHERE b2.id = y.aircraft_at_id)
            || ', not ' || origin_name
            ELSE '' END
    || coalesce('; crew unavailable: ' || crew_out, '')
    || coalesce('; ' || aircraft_id || ': ' || equipment_out || ', and ' || origin_name
                || ' has none', ''),
    '; '), '') AS risk_reason
FROM y;

CREATE VIEW checks_live AS
SELECT k.*, CASE WHEN k.planned_start > c.now THEN 'planned'
                 WHEN k.planned_finish > c.now THEN 'in_progress' ELSE 'completed' END AS status
FROM checks k, clock c;

CREATE VIEW downtime_live AS
SELECT d.id, d.downtime_no, d.cause, d.started_at, d.expected_return, d.defect_id,
       CASE WHEN d.ended_at <= c.now THEN d.ended_at END AS ended_at,
       round((julianday(CASE WHEN d.ended_at IS NULL OR d.ended_at > c.now
                             THEN c.now ELSE d.ended_at END)
              - julianday(d.started_at)) * 24, 1) AS hours_lost,
       CASE WHEN d.ended_at IS NULL OR d.ended_at > c.now THEN 'active' ELSE 'ended' END AS status,
       d.aircraft_id, d.base_id
FROM downtime d, clock c WHERE d.started_at <= c.now;

CREATE VIEW daily_utilisation AS
SELECT f.aircraft_id, substr(f.departure, 1, 10) AS day,
       round(sum(f.block_hours), 2) AS flight_hours, count(*) AS cycles
FROM flights_live f WHERE f.status = 'landed'
GROUP BY f.aircraft_id, substr(f.departure, 1, 10);

CREATE VIEW aircraft_live AS
WITH c AS (SELECT now, since_90d FROM clock),
ok AS (SELECT f.* FROM flights f
       WHERE NOT EXISTS (SELECT 1 FROM out_of_service o
                         WHERE o.aircraft_id = f.aircraft_id AND o.started_at <= f.departure
                           AND f.departure < o.until)),
cur AS (SELECT f.* FROM ok f, c WHERE f.departure <= c.now AND f.arrival > c.now),
last AS (SELECT f.aircraft_id, f.destination_id, max(f.arrival) AS arrival FROM ok f, c
         WHERE f.arrival <= c.now GROUP BY f.aircraft_id),
down AS (SELECT d.aircraft_id, d.base_id FROM downtime d, c
         WHERE d.started_at <= c.now AND (d.ended_at IS NULL OR d.ended_at > c.now)),
dr AS (SELECT f.aircraft_id,
              1.0 - sum(CASE WHEN f.delay_cause = 'technical' AND f.delay_minutes > 15
                             THEN 1 ELSE 0 END) * 1.0 / count(f.id) AS dispatch_reliability
       FROM flights f, c
       WHERE f.departure <= c.now AND f.departure > c.since_90d
       GROUP BY f.aircraft_id)
SELECT a.id, a.serial_number, a.aircraft_type, a.seats, a.entered_service, a.planned_daily_hours,
       a.role,
       a.home_base_id, a.home_base_from,
       CASE WHEN cur.id IS NULL THEN 'on_ground' ELSE 'airborne' END AS flight_status,
       cur.id AS current_flight_id,
       CASE WHEN cur.id IS NULL
            THEN coalesce(down.base_id, last.destination_id, a.home_base_id) END AS located_at_id,
       round(dr.dispatch_reliability, 4) AS dispatch_reliability
FROM aircraft a
LEFT JOIN cur ON cur.aircraft_id = a.id
LEFT JOIN last ON last.aircraft_id = a.id
LEFT JOIN down ON down.aircraft_id = a.id
LEFT JOIN dr ON dr.aircraft_id = a.id;
"""


# The short names engineers write in tech logs; parts without a standard one keep the full name.
ABBREVIATIONS = {
    "Air data computer": "ADC",
    "Auxiliary power unit": "APU",
    "DC generator": "DC GEN",
    "Flight management computer": "FMC",
    "GPS receiver": "GPS",
    "Integrated drive generator": "IDG",
    "VHF radio": "VHF",
    "Weather radar": "WXR",
    "Pressurisation controller": "CPC",
    "Air conditioning pack": "PACK",
    "Main battery": "MAIN BAT",
    "Engine": "ENG",
    "Propeller": "PROP",
}


def _abbreviation(part: str) -> str | None:
    """ "Air data computer 2" -> "ADC 2"; a side or number carries over."""
    base, _, suffix = part.rpartition(" ")
    if not (suffix.isdigit() or suffix in ("L", "R")):
        base, suffix = part, ""
    short = ABBREVIATIONS.get(base)
    return f"{short} {suffix}".strip() if short else None


FLIGHTS_KEPT_DAYS = 14


def _trim_flights() -> int:
    """Keep two weeks of past flights. Older days stay as daily utilisation and a stored 90-day
    dispatch rate, so trends and reliability read the same with far fewer flights to list."""
    con = sqlite3.connect(DATA_DIR / "mro.db")
    try:
        (day,) = con.execute(f"SELECT date(now, '-{FLIGHTS_KEPT_DAYS} days') FROM clock").fetchone()
        # Typed columns: a table made AS SELECT from a view is untyped, read as blobs.
        con.executescript("""
CREATE TABLE utilisation_history (aircraft_id TEXT, day TEXT, flight_hours REAL, cycles INTEGER);
CREATE TABLE dispatch_90d (aircraft_id TEXT PRIMARY KEY, dispatch_reliability REAL);
INSERT INTO dispatch_90d SELECT id, dispatch_reliability FROM aircraft_live;""")
        con.execute(
            "INSERT INTO utilisation_history SELECT * FROM daily_utilisation WHERE day < ?", (day,)
        )
        con.execute("DELETE FROM flights WHERE substr(departure, 1, 10) < ?", (day,))
        con.execute("DELETE FROM flight_crew WHERE flight_id NOT IN (SELECT id FROM flights)")
        util, live = (
            con.execute("SELECT sql FROM sqlite_master WHERE name = ?", (n,)).fetchone()[0]
            for n in ("daily_utilisation", "aircraft_live")
        )
        dr = re.compile(r"dr AS \(SELECT f\.aircraft_id,.*?GROUP BY f\.aircraft_id\)", re.S)
        assert dr.search(live), "aircraft_live no longer has the dispatch CTE this trims"
        con.executescript(
            "DROP VIEW daily_utilisation;\n"
            + util.replace(
                "AS\nSELECT", "AS\nSELECT * FROM utilisation_history UNION ALL\nSELECT", 1
            )
            + ";\n"
            + "DROP VIEW aircraft_live;\n"
            + dr.sub("dr AS (SELECT aircraft_id, dispatch_reliability FROM dispatch_90d)", live)
            + ";\n"
        )
        con.commit()
        con.execute("VACUUM")
        return con.execute("SELECT count(*) FROM flights").fetchone()[0]
    finally:
        con.close()


def set_clock_offset(hours: float) -> None:
    """Shift the clock the live views read (positions, flight and downtime status)."""
    con = sqlite3.connect(DATA_DIR / "mro.db")
    try:
        con.execute("UPDATE demo_clock SET offset_minutes = ?", (round(hours * 60),))
        con.commit()
    finally:
        con.close()


def _write_sqlite(tables: dict[str, list[dict]]) -> None:
    con = sqlite3.connect(DATA_DIR / "mro.db")
    try:
        for table, rows in tables.items():
            if table.startswith("_") or not rows:
                continue
            cols = list(rows[0])
            types = {
                c: next(
                    (
                        "INTEGER"
                        if isinstance(r[c], int) and not isinstance(r[c], bool)
                        else "REAL"
                        if isinstance(r[c], float)
                        else "TEXT"
                    )
                    for r in rows
                    if r[c] is not None
                )
                if any(r[c] is not None for r in rows)
                else "TEXT"
                for c in cols
            }
            con.execute(f"CREATE TABLE {table} ({', '.join(f'{c} {types[c]}' for c in cols)})")
            con.executemany(
                f"INSERT INTO {table} VALUES ({', '.join('?' for _ in cols)})",
                [tuple(r[c] for c in cols) for r in rows],
            )
        con.executescript(VIEWS)
        con.commit()
    finally:
        con.close()


FEED_BEFORE = timedelta(hours=2)
FEED_AFTER = timedelta(hours=48)


def _parse(iso: str) -> datetime:
    return datetime.fromisoformat(iso.replace("Z", "+00:00"))


def _altitude(frac: float, block_h: float, jet: bool = False) -> float:
    """Climb over the first 15% of a leg, cruise, descend over the last 20%."""
    cruise = (
        (37000.0 if block_h > 1.5 else 31000.0) if jet else (17000.0 if block_h > 1.0 else 11000.0)
    )
    if frac < 0.15:
        return round(cruise * frac / 0.15, -1)
    if frac > 0.8:
        return round(cruise * (1 - frac) / 0.2, -1)
    return cruise


def _write_feed(tables: dict[str, list[dict]], now: datetime, offset: timedelta) -> int:
    """A recorded transponder feed (position, track, ground speed, altitude) per aircraft.

    Readings are timed in real time but follow the schedule on the demo clock (real time plus
    `offset`), so they agree with the flight status the SQLite views report."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    bases = {b["id"]: (b["lon"], b["lat"]) for b in tables["bases"]}
    topics: list[str] = []
    times: list[datetime] = []
    values: list[str] = []

    def emit(reg: str, t: datetime, pos: tuple[float, float], track, speed, alt) -> None:
        # One message per report, carrying every observation (each binding picks its `field`).
        topics.append(f"adsb/{reg}")
        times.append((t - offset).astimezone(UTC).replace(tzinfo=None))
        values.append(
            json.dumps(
                {
                    "position": {
                        "type": "Point",
                        "coordinates": [round(pos[0], 5), round(pos[1], 5)],
                    },
                    "track": track,
                    "ground_speed": speed,
                    "altitude": alt,
                }
            )
        )

    for a in tables["aircraft"]:
        reg = a["id"]
        out = [
            (_parse(d["started_at"]), _parse(d["expected_return"]))
            for d in tables["downtime"]
            if d["aircraft_id"] == reg and d["expected_return"] and not d["ended_at"]
        ]
        legs = sorted(
            (_parse(f["departure"]), _parse(f["arrival"]), f)
            for f in tables["flights"]
            if f["aircraft_id"] == reg and not any(s <= _parse(f["departure"]) < e for s, e in out)
        )
        down = [
            (
                _parse(d["started_at"]),
                _parse(d["ended_at"]) if d["ended_at"] else None,
                d["base_id"],
            )
            for d in tables["downtime"]
            if d["aircraft_id"] == reg
        ]
        stand = (0.004 * (a["stand"] % 3 - 1), 0.003 * (a["stand"] // 3 - 0.5))
        t, end = now + offset - FEED_BEFORE, now + offset + FEED_AFTER
        i = 0  # first leg not yet landed
        track = 0.0
        while t < end:
            while i < len(legs) and legs[i][1] <= t:
                track = legs[i][2]["track_deg"]
                i += 1
            leg = legs[i] if i < len(legs) and legs[i][0] <= t else None
            if leg is not None:
                dep, arr, f = leg
                frac = (t - dep) / (arr - dep)
                (x0, y0), (x1, y1) = bases[f["origin_id"]], bases[f["destination_id"]]
                pos = (x0 + (x1 - x0) * frac, y0 + (y1 - y0) * frac)
                emit(
                    reg,
                    t,
                    pos,
                    f["track_deg"],
                    f["ground_speed_kt"],
                    _altitude(frac, f["block_hours"], reg in JETS),
                )
                t += timedelta(seconds=10)
                continue
            active = next((b for s, e, b in down if s <= t and (e is None or e > t)), None)
            base = active or (legs[i - 1][2]["destination_id"] if i else a["home_base_id"])
            x, y = bases[base]
            emit(reg, t, (x + stand[0], y + stand[1]), track, 0, 0)
            next_dep = legs[i][0] if i < len(legs) else end
            t = min(t + timedelta(minutes=2), max(next_dep, t + timedelta(seconds=1)))

    order = sorted(range(len(times)), key=times.__getitem__)
    pq.write_table(
        pa.table(
            {
                "topic": [topics[k] for k in order],
                "t": pa.array([times[k] for k in order], pa.timestamp("us")),
                "value": [values[k] for k in order],
            }
        ),
        DATA_DIR / "adsb_feed.parquet",
    )
    return len(times)


def _write_stores(work_orders: list[dict]) -> None:
    """Work-order history, and empty availability stores the assessment fills."""
    COMPONENTS_DIR.mkdir(parents=True, exist_ok=True)
    duck = duckdb.connect()
    try:
        cols = {
            "id": "VARCHAR",
            "work_order": "VARCHAR",
            "raised_at": "VARCHAR",
            "completed_at": "VARCHAR",
            "description": "VARCHAR",
            "labour_hours": "DOUBLE",
            "labour_cost": "DOUBLE",
            "parts_cost": "DOUBLE",
            "total_cost": "DOUBLE",
            "part_eta": "VARCHAR",
            "status": "VARCHAR",
            "priority": "VARCHAR",
            "aircraft_id": "VARCHAR",
            "defect_id": "VARCHAR",
            "subject_id": "VARCHAR",
        }
        duck.execute(f"CREATE TABLE wo ({', '.join(f'{c} {t}' for c, t in cols.items())})")
        duck.executemany(
            f"INSERT INTO wo VALUES ({', '.join('?' for _ in cols)})",
            [tuple(r[c] for c in cols) for r in work_orders],
        )
        duck.execute(
            f"COPY wo TO '{(COMPONENTS_DIR / 'work_orders.parquet').as_posix()}' (FORMAT PARQUET)"
        )
        for store, extra in (("availability", ", ''::VARCHAR AS cause"), ("system_status", "")):
            duck.execute(
                "COPY (SELECT ''::VARCHAR AS entity_id, ''::VARCHAR AS assessed_at, "
                "''::VARCHAR AS status"
                f"{extra}, ''::VARCHAR AS reason WHERE false) "
                f"TO '{(COMPONENTS_DIR / f'{store}.parquet').as_posix()}' (FORMAT PARQUET)"
            )
        empty = ", ".join(
            f"NULL::VARCHAR AS {c}"
            for c in (
                "id",
                "flight_id",
                "planned_at",
                "kind",
                "aircraft_id",
                "crew_id",
                "replaces_crew_id",
                "ferry_from_id",
                "summary",
            )
        )
        duck.execute(
            f"COPY (SELECT {empty} WHERE false) "
            f"TO '{(COMPONENTS_DIR / 'recovery.parquet').as_posix()}' (FORMAT PARQUET)"
        )
    finally:
        duck.close()


def _compile() -> None:
    from henosis.cli.cmd_compile import compile_command
    from henosis.cli.cmd_sync import sync_command

    with phase("compiling the ontology", indent="    ", own_output=True):
        compile_command(project=HERE)
    with phase("building the graph index", indent="    ", own_output=True):
        sync_command(project=HERE, max_rows=None)


def _assess() -> None:
    """Run the availability assessment on every aircraft."""
    import sys

    from henosis.components import register_component
    from henosis.engine.engine import HenosisEngine

    sys.path.insert(0, str(HERE))
    from components.availability_assessment import AvailabilityAssessment
    from components.disruption_recovery import DisruptionRecovery

    register_component("availability_assessment", AvailabilityAssessment)
    register_component("disruption_recovery", DisruptionRecovery)
    with (
        phase("assessing availability", indent="    ") as step,
        HenosisEngine(HERE, read_only=True) as engine,
    ):
        fleet = engine.select("entity.type == 'Aircraft'", limit=100).items
        for done, aircraft in enumerate(fleet, start=1):
            step.count(done, len(fleet), "aircraft")
            engine.perform_action("assess_availability", aircraft.id, {})
    with (
        phase("planning recovery", indent="    "),
        HenosisEngine(HERE, read_only=True) as engine,
    ):
        engine.perform_action("plan_recovery")
    # Seeding actions are setup, not activity: start the demo with an empty action log.
    (HERE / ".henosis" / "action_log.jsonl").unlink(missing_ok=True)
    with phase("requests waiting for approval", indent="    "), HenosisEngine(HERE) as engine:
        _example_requests(engine)


def _example_requests(engine: HenosisEngine) -> None:
    """Two fixes from the recovery plan, asked for but not yet approved: one by the agent, one
    by a controller. They show on Approvals even where actions are switched off."""
    asked: set[str] = set()
    for plan in engine.list_entities("RecoveryAction", limit=500).items:
        links = {r.relationship: r.target for r in engine.get_relationships(plan.id).items}
        flight = links.get("flight")
        if flight is None:
            continue
        if "reassign_flight" not in asked and (to := links.get("replacement_aircraft")):
            reg = to.identity.get("registration")
            engine.perform_action("reassign_flight", flight.id, {"to_aircraft": reg}, "agent")
            asked.add("reassign_flight")
        elif "assign_crew" not in asked and (crew := links.get("replacement_crew")):
            no = crew.identity.get("employee_no")
            engine.perform_action("assign_crew", flight.id, {"with_crew": no}, "duty controller")
            asked.add("assign_crew")
        if len(asked) == 2:
            break


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the aircraft fleet demo project.")
    parser.add_argument(
        "--no-actions", action="store_true", help="seed and compile only; skip the assessment"
    )
    parser.add_argument(
        "--clock-offset-hours",
        type=float,
        default=0.0,
        help="run the demo clock ahead of (or behind) real time, e.g. 10 to see flights at night",
    )
    args = parser.parse_args()

    now = datetime.now(UTC).replace(second=0, microsecond=0)
    with phase("building the synthetic fleet", indent="    "):
        tables = build(now, random.Random(42))

    shutil.rmtree(DATA_DIR, ignore_errors=True)
    DATA_DIR.mkdir(parents=True)
    with phase("maintenance system (SQLite)", indent="    "):
        _write_sqlite(tables)
        set_clock_offset(args.clock_offset_hours)
        print(
            f"kept {_trim_flights()} flights ({FLIGHTS_KEPT_DAYS} days back, {AHEAD_DAYS} ahead)",
            flush=True,
        )
    with phase("work-order history (Parquet)", indent="    "):
        _write_stores(tables["_work_orders"])
    with phase("transponder feed (Parquet replay)", indent="    "):
        n = _write_feed(tables, now, timedelta(hours=args.clock_offset_hours))
        print(f"wrote {n} feed readings", flush=True)
    with phase("3D model (glTF)", indent="    "):
        import glb_gen
        import glb_jet

        models = DATA_DIR / "documents" / "models"
        glb_gen.generate(models)
        glb_gen.write_glb(models / "jet.glb", glb_jet.aircraft())
        for reg in REGISTRATIONS:  # each aircraft's own model file, by type
            shutil.copyfile(models / _profile(reg)["model"], models / f"aircraft_{reg}.glb")

    counts = {k: len(v) for k, v in tables.items()}
    print(f"seeded {DATA_DIR / 'mro.db'}: {counts}", flush=True)
    _compile()
    if not args.no_actions:
        _assess()


if __name__ == "__main__":
    main()
