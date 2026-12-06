"""glTF-binary model of a narrowbody twin jet (737-800 proportions) for the fleet example.

Same frame and zones as glb_gen's turboprop: metres, x forward (nose at +x), y up from the
ground, z to the right wing; each zone its own node tagged `extras.zone`. The seed pins jet
components with `ANCHORS` and defects with `surface_point`.
"""

from __future__ import annotations

import math
import random

from glb_gen import (
    ZONES,
    Mesh,
    Vec,
    _box,
    _foil,
    _hexa,
    _lathe,
    _lathe_part,
    _loft,
    _wheel,
    skin_patch,
)

FUSE_Y, FUSE_R = 3.1, 1.88
NOSE_X, TAIL_X = 19.6, -19.8
WING_Y, WING_ROOT_Z, WING_TIP_Z = 2.3, 0.8, 16.6
ENGINE_Z, ENGINE_Y = 4.9, 1.5
GEAR_Z, GEAR_X, NOSE_GEAR_X = 2.9, -1.2, 15.9


def _wing_station(side: int, t: float) -> tuple[float, float, float, float]:
    """Leading edge x, chord, y and z of the swept wing at span fraction t."""
    z = side * (WING_ROOT_Z + t * (WING_TIP_Z - WING_ROOT_Z))
    return 4.0 - 7.2 * t, 6.4 - 5.0 * t, WING_Y + 1.6 * t, z


def _wing(side: int) -> list[tuple[Mesh, str]]:
    def station(t: float) -> list[Vec]:
        lead, chord, y, z = _wing_station(side, t)
        return _foil(lead, chord, lambda x, v: (x, y + v, z), 1.1)

    skin = _loft([station(t) for t in (0.0, 0.2, 0.4, 0.6, 0.8, 1.0)])
    lead, chord, y, z = _wing_station(side, 1.0)

    def winglet(h: float) -> list[Vec]:
        return _foil(
            lead - 0.6 * h,
            chord * (1 - 0.45 * h),
            lambda x, v: (x, y + h * 2.4, z + side * 0.25 * h + v),
            1.0,
        )

    return [
        (skin, "paint"),
        (_loft([winglet(h) for h in (0.0, 0.5, 1.0)]), "accent"),
    ]


def _engine(side: int) -> list[tuple[Mesh, str]]:
    z = side * ENGINE_Z

    def shift(mesh: Mesh) -> Mesh:
        pos = mesh[0][:]
        for i in range(2, len(pos), 3):
            pos[i] += z
        return pos, mesh[1], mesh[2]

    nacelle = shift(
        _lathe(
            [
                (6.3, 0.88, ENGINE_Y),
                (6.1, 1.0, ENGINE_Y),
                (5.2, 1.04, ENGINE_Y),
                (3.2, 0.98, ENGINE_Y),
                (2.2, 0.8, ENGINE_Y + 0.05),
                (2.0, 0.58, ENGINE_Y + 0.05),
                (0.6, 0.45, ENGINE_Y + 0.08),
                (-0.4, 0.12, ENGINE_Y + 0.1),
            ],
            40,
        )
    )
    fan = shift(_lathe([(6.0, 0.02, ENGINE_Y), (5.95, 0.86, ENGINE_Y)], 40))
    spinner = shift(_lathe([(6.25, 0.02, ENGINE_Y), (5.9, 0.28, ENGINE_Y)], 20))
    pylon = _box((2.9, ENGINE_Y + 1.0, z), (2.0, 0.2, 0.2))  # strut from the nacelle to the wing
    return [(nacelle, "paint"), (fan, "glass"), (spinner, "metal"), (pylon, "paint")]


def _gear() -> list[tuple[Mesh, str]]:
    parts: list[tuple[Mesh, str]] = []
    for side in (-1, 1):
        z = side * GEAR_Z
        parts.append((_box((GEAR_X, 1.3, z), (0.28, 1.6, 0.28)), "metal"))
        for dz in (-0.32, 0.32):
            parts.append((_wheel((GEAR_X, 0.56, z + dz), 0.56, 0.36), "tyre"))
    parts.append((_box((NOSE_GEAR_X, 0.95, 0), (0.18, 1.2, 0.18)), "metal"))
    for dz in (-0.2, 0.2):
        parts.append((_wheel((NOSE_GEAR_X, 0.35, dz), 0.35, 0.22), "tyre"))
    return parts


def _fuselage_rings(x0: float, x1: float) -> list[tuple[float, float, float]]:
    profile = [
        (TAIL_X, 0.12, 4.15),
        (-18.2, 0.55, 3.95),
        (-15.8, 1.2, 3.6),
        (-13.0, 1.7, 3.25),
        (-11.0, FUSE_R, FUSE_Y),
        (13.5, FUSE_R, FUSE_Y),
        (15.4, 1.8, 3.02),
        (17.0, 1.55, 2.92),
        (18.3, 1.12, 2.82),
        (19.2, 0.6, 2.72),
        (NOSE_X, 0.05, 2.68),
    ]
    return [p for p in profile if x1 <= p[0] <= x0]


def aircraft() -> dict[str, list[tuple[Mesh, str]]]:
    zones: dict[str, list[tuple[Mesh, str]]] = {z: [] for z in ZONES}
    zones["nose"].append((_lathe(_fuselage_rings(NOSE_X, 13.5), 56), "paint"))
    for side in (-1, 1):
        zones["nose"].append(
            (
                _hexa(
                    [
                        (17.2, 3.75, side * 0.25),
                        (18.15, 3.45, side * 0.22),
                        (18.0, 3.45, side * 0.95),
                        (17.1, 3.72, side * 1.25),
                        (17.2, 4.05, side * 0.25),
                        (18.0, 3.72, side * 0.22),
                        (17.85, 3.7, side * 0.9),
                        (17.05, 3.98, side * 1.2),
                    ]
                ),
                "glass",
            )
        )
    zones["fuselage"].append((_lathe(_fuselage_rings(13.5, -11.0), 56), "paint"))
    for i in range(43):
        x = 12.0 - i * 0.53
        if -1.9 < x < -0.6:
            continue  # overwing exits
        for side in (-1, 1):
            zones["fuselage"].append(
                (skin_patch(x, 0.26, FUSE_R, FUSE_Y, 3.55, 0.36, side), "glass")
            )
    # Doors as curved panels on the skin, forward and aft on both sides.
    for x in (12.9, -10.4):
        for side in (-1, 1):
            zones["fuselage"].append(
                (skin_patch(x, 0.84, FUSE_R, FUSE_Y, 3.1, 1.85, side), "belly")
            )
    zones["tail"].append((_lathe(_fuselage_rings(-11.0, TAIL_X), 56), "paint"))

    def fin(h: float) -> list[Vec]:
        y = 4.75 + h * 6.6
        return _foil(-11.6 - 4.6 * h, 6.6 - 4.2 * h, lambda x, v: (x, y, v), 0.95)

    zones["tail"].append((_loft([fin(h) for h in (0.0, 0.35, 0.7, 1.0)]), "accent"))
    for side in (-1, 1):

        def stab(t: float, side: int = side) -> list[Vec]:
            z = side * (0.5 + t * 6.4)
            return _foil(
                -14.6 - 3.9 * t, 4.1 - 2.7 * t, lambda x, v: (x, 4.0 + 0.75 * t + v, z), 1.0
            )

        zones["tail"].append((_loft([stab(t) for t in (0.0, 0.5, 1.0)]), "paint"))
    cheat = _fuselage_rings(18.5, -16.0)
    for a0, a1 in ((-0.16, -0.06), (math.pi + 0.06, math.pi + 0.16)):
        for zone, lo, hi in (("nose", 13.5, 99), ("fuselage", -11.0, 13.5), ("tail", -99, -11.0)):
            rings = [(x, r + 0.012, cy) for x, r, cy in cheat if lo <= x <= hi]
            if len(rings) > 1:
                zones[zone].append((_lathe_part(rings, a0, a1), "accent"))
    zones["left_wing"] += _wing(-1)
    zones["right_wing"] += _wing(1)
    zones["left_engine"] += _engine(-1)
    zones["right_engine"] += _engine(1)
    zones["landing_gear"] += _gear()
    return zones


ANCHORS: dict[str, Vec] = {
    "Air conditioning pack 1": (-1.0, 1.5, -0.7),
    "Air conditioning pack 2": (-1.0, 1.5, 0.7),
    "Autopilot computer": (16.0, 2.4, 0.4),
    "Flight management computer": (16.2, 2.4, -0.4),
    "VHF radio 1": (15.0, 2.0, -0.5),
    "VHF radio 2": (15.0, 2.0, 0.5),
    "Integrated drive generator 1": (3.4, ENGINE_Y - 0.6, -ENGINE_Z),
    "Integrated drive generator 2": (3.4, ENGINE_Y - 0.6, ENGINE_Z),
    "Main battery": (16.5, 2.2, 0.6),
    "Aileron actuator": (-5.0, WING_Y + 1.3, -13.5),
    "Spoiler actuator": (-3.2, WING_Y + 0.7, 7.0),
    "Elevator actuator": (-17.5, 4.5, 2.5),
    "Rudder actuator": (-16.5, 7.5, 0.0),
    "Stabiliser trim actuator": (-15.5, 4.1, 0.0),
    "Fuel boost pump L": (1.0, WING_Y + 0.15, -4.0),
    "Fuel boost pump R": (1.0, WING_Y + 0.15, 4.0),
    "Hydraulic pump A": (3.0, ENGINE_Y - 0.4, -ENGINE_Z),
    "Hydraulic pump B": (3.0, ENGINE_Y - 0.4, ENGINE_Z),
    "Standby hydraulic pump": (-6.0, 1.8, 0.0),
    "Engine anti-ice valve": (6.0, ENGINE_Y + 0.9, -ENGINE_Z),
    "Wing anti-ice valve": (2.5, WING_Y + 0.3, 3.0),
    "Windshield heat": (17.6, 3.6, 0.0),
    "Bleed air valve 1": (2.6, ENGINE_Y + 0.9, -ENGINE_Z),
    "Bleed air valve 2": (2.6, ENGINE_Y + 0.9, ENGINE_Z),
    "Pressurisation controller": (-12.0, 2.4, 0.0),
    "Main gear L": (GEAR_X, 1.4, -GEAR_Z),
    "Main gear R": (GEAR_X, 1.4, GEAR_Z),
    "Nose gear": (NOSE_GEAR_X, 1.0, 0.0),
    "Nose steering actuator": (NOSE_GEAR_X, 1.4, 0.15),
    "GPS receiver 1": (4.0, 5.0, -0.3),
    "GPS receiver 2": (4.0, 5.0, 0.3),
    "Air data computer 1": (16.5, 2.3, -0.6),
    "Air data computer 2": (16.5, 2.3, 0.6),
    "Weather radar": (19.4, 2.7, 0.0),
    "Auxiliary power unit": (-19.0, 4.1, 0.0),
    "Fuselage structure": (0.0, FUSE_Y + FUSE_R, 0.0),
    "Left wing structure": (-2.0, WING_Y + 0.6, -8.0),
    "Right wing structure": (-2.0, WING_Y + 0.6, 8.0),
    "Empennage structure": (-15.5, 8.0, 0.0),
    "Thrust reverser 1": (1.8, ENGINE_Y + 0.7, -ENGINE_Z),
    "Thrust reverser 2": (1.8, ENGINE_Y + 0.7, ENGINE_Z),
    "Engine 1": (4.2, ENGINE_Y + 0.9, -ENGINE_Z),
    "Engine 2": (4.2, ENGINE_Y + 0.9, ENGINE_Z),
}


def surface_point(zone: str, rng: random.Random) -> Vec:
    """A point on the skin of a zone, for placing a defect."""

    def fuselage_at(x: float) -> Vec:
        rings = _fuselage_rings(NOSE_X, TAIL_X)
        for (xa, ra, ya), (xb, rb, yb) in zip(rings, rings[1:], strict=False):
            if xa <= x <= xb:
                t = (x - xa) / (xb - xa)
                r, cy = ra + t * (rb - ra), ya + t * (yb - ya)
                a = rng.uniform(-0.3 * math.pi, 1.3 * math.pi)
                return (x, cy + r * math.sin(a), r * math.cos(a))
        return (x, FUSE_Y, 0.0)

    if zone == "nose":
        return fuselage_at(rng.uniform(15.0, 18.8))
    if zone == "fuselage":
        return fuselage_at(rng.uniform(-10.5, 13.0))
    if zone == "tail":
        if rng.random() < 0.5:
            h = rng.uniform(0.1, 0.9)
            lead, chord = -11.6 - 4.6 * h, 6.6 - 4.2 * h
            return (
                lead - rng.uniform(0.15, 0.6) * chord,
                4.75 + 6.6 * h,
                rng.choice((-1, 1)) * 0.06 * chord,
            )
        return fuselage_at(rng.uniform(-17.5, -11.5))
    if zone in ("left_wing", "right_wing"):
        side = -1 if zone == "left_wing" else 1
        lead, chord, y, z = _wing_station(side, rng.uniform(0.15, 0.95))
        skin = 0.09 * chord if rng.random() < 0.6 else -0.04 * chord
        return (round(lead - rng.uniform(0.1, 0.7) * chord, 3), y + skin, z)
    if zone in ("left_engine", "right_engine"):
        side = -1 if zone == "left_engine" else 1
        a = rng.uniform(0, 2 * math.pi)
        return (
            rng.uniform(2.5, 5.8),
            ENGINE_Y + 1.0 * math.sin(a),
            side * ENGINE_Z + 1.0 * math.cos(a),
        )
    if rng.random() < 0.3:
        return (NOSE_GEAR_X, rng.uniform(0.4, 1.4), 0.12)
    return (GEAR_X, rng.uniform(0.6, 2.0), rng.choice((-1, 1)) * GEAR_Z + 0.15)
