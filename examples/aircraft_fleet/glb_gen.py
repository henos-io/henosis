"""glTF-binary aircraft model for the fleet example, written by seed_demo.py to
data/documents/models/aircraft.glb (the Aircraft `aircraft_model` document).

A generic high-wing twin turboprop, pure stdlib. Frame: metres, x forward
(nose at +x), y up from the ground, z to the right wing. Each zone is its own
node tagged `extras.zone`, so a viewer can frame one zone at a time; the seed
places defects and components with `surface_point` and `ANCHORS`, in the same
frame.
"""

from __future__ import annotations

import json
import math
import random
import struct
from pathlib import Path

Vec = tuple[float, float, float]
Mesh = tuple[list[float], list[float], list[int]]

MATERIALS: dict[str, dict] = {
    "paint": {
        "baseColorFactor": [0.9, 0.91, 0.93, 1],
        "metallicFactor": 0.1,
        "roughnessFactor": 0.45,
    },
    "belly": {
        "baseColorFactor": [0.6, 0.63, 0.67, 1],
        "metallicFactor": 0.2,
        "roughnessFactor": 0.5,
    },
    "glass": {
        "baseColorFactor": [0.12, 0.15, 0.2, 1],
        "metallicFactor": 0.4,
        "roughnessFactor": 0.15,
    },
    "boot": {
        "baseColorFactor": [0.16, 0.16, 0.17, 1],
        "metallicFactor": 0.0,
        "roughnessFactor": 0.8,
    },
    "metal": {
        "baseColorFactor": [0.55, 0.58, 0.62, 1],
        "metallicFactor": 0.8,
        "roughnessFactor": 0.35,
    },
    "tyre": {
        "baseColorFactor": [0.08, 0.08, 0.09, 1],
        "metallicFactor": 0.0,
        "roughnessFactor": 0.9,
    },
    "accent": {
        "baseColorFactor": [0.13, 0.27, 0.52, 1],
        "metallicFactor": 0.15,
        "roughnessFactor": 0.4,
    },
}

# A cambered airfoil (NACA 2412) as one loop: chord 0 at the leading edge, 1 at the trailing edge.
_AIRFOIL_UPPER = [
    (1.0, 0.0013),
    (0.9, 0.0208),
    (0.7, 0.0505),
    (0.5, 0.0683),
    (0.3, 0.0788),
    (0.2, 0.0757),
    (0.1, 0.0597),
    (0.05, 0.044),
    (0.025, 0.032),
    (0.0, 0.0),
]
_AIRFOIL_LOWER = [
    (0.025, -0.017),
    (0.05, -0.0227),
    (0.1, -0.029),
    (0.2, -0.0301),
    (0.3, -0.0273),
    (0.5, -0.0189),
    (0.7, -0.011),
    (0.9, -0.0038),
    (1.0, -0.0013),
]
AIRFOIL = _AIRFOIL_UPPER + _AIRFOIL_LOWER

ZONES = {
    "nose": "Nose and cockpit",
    "fuselage": "Fuselage",
    "tail": "Tail",
    "left_wing": "Left wing",
    "right_wing": "Right wing",
    "left_engine": "Left engine",
    "right_engine": "Right engine",
    "landing_gear": "Landing gear",
}

FUSE_Y, FUSE_R = 2.4, 1.35
WING_Y, WING_ROOT_Z, WING_TIP_Z = 3.7, 0.0, 12.3
ENGINE_Z, ENGINE_Y = 4.1, 3.3
NOSE_X, TAIL_X = 11.5, -11.2


def _lathe(rings: list[tuple[float, float, float]], segments: int = 32) -> Mesh:
    """Surface of revolution about the x axis: rings of (x, radius, centre y)."""
    pos: list[float] = []
    nor: list[float] = []
    idx: list[int] = []
    for x, r, cy in rings:
        for i in range(segments + 1):
            a = 2 * math.pi * i / segments
            c, s = math.cos(a), math.sin(a)
            pos.extend((x, cy + r * s, r * c))
            nor.extend((0.0, s, c))
    row = segments + 1
    for k in range(len(rings) - 1):
        for i in range(segments):
            a, b = k * row + i, (k + 1) * row + i
            idx.extend((a, b, b + 1, a, b + 1, a + 1))
    return pos, nor, idx


def _lathe_part(
    rings: list[tuple[float, float, float]], a0: float, a1: float, segments: int = 6
) -> Mesh:
    """A strip of a surface of revolution between angles a0 and a1 (e.g. a livery stripe)."""
    pos: list[float] = []
    nor: list[float] = []
    idx: list[int] = []
    for x, r, cy in rings:
        for i in range(segments + 1):
            a = a0 + (a1 - a0) * i / segments
            c, s = math.cos(a), math.sin(a)
            pos.extend((x, cy + r * s, r * c))
            nor.extend((0.0, s, c))
    row = segments + 1
    for k in range(len(rings) - 1):
        for i in range(segments):
            a, b = k * row + i, (k + 1) * row + i
            idx.extend((a, b, b + 1, a, b + 1, a + 1))
    return pos, nor, idx


def skin_patch(
    x: float, width: float, r: float, cy: float, y: float, height: float, side: int
) -> Mesh:
    """A window or door on the curved skin, centred at height y; side -1 left, +1 right."""
    a = math.asin(max(-1.0, min(1.0, (y - cy) / r)))
    da = height / (2 * r)
    mid = a if side > 0 else math.pi - a
    rings = [(x - width / 2, r + 0.01, cy), (x + width / 2, r + 0.01, cy)]
    return _lathe_part(rings, mid - da, mid + da, 4)


def _loft(sections: list[list[Vec]]) -> Mesh:
    """A smooth surface through closed cross-sections with the same point count, ends capped."""
    n = len(sections[0])
    pos = [c for sec in sections for p in sec for c in p]
    idx: list[int] = []
    for k in range(len(sections) - 1):
        for i in range(n):
            a, b = k * n + i, k * n + (i + 1) % n
            c, d = (k + 1) * n + i, (k + 1) * n + (i + 1) % n
            idx.extend((a, c, d, a, d, b))
    for k in (0, len(sections) - 1):  # fan caps from the section's centre
        centre = [sum(p[j] for p in sections[k]) / n for j in range(3)]
        mid = len(pos) // 3
        pos.extend(centre)
        for i in range(n):
            idx.extend((mid, k * n + i, k * n + (i + 1) % n))
    acc = [0.0] * len(pos)
    for t in range(0, len(idx), 3):
        i0, i1, i2 = idx[t : t + 3]
        p0, p1, p2 = (pos[3 * i0 : 3 * i0 + 3], pos[3 * i1 : 3 * i1 + 3], pos[3 * i2 : 3 * i2 + 3])
        u = [p1[j] - p0[j] for j in range(3)]
        v = [p2[j] - p0[j] for j in range(3)]
        fn = (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])
        for i in (i0, i1, i2):
            for j in range(3):
                acc[3 * i + j] += fn[j]
    nor: list[float] = []
    for i in range(0, len(acc), 3):
        ln = math.sqrt(acc[i] ** 2 + acc[i + 1] ** 2 + acc[i + 2] ** 2) or 1.0
        nor.extend((acc[i] / ln, acc[i + 1] / ln, acc[i + 2] / ln))
    return pos, nor, idx


def _foil(lead: float, chord: float, place, thickness: float = 1.0) -> list[Vec]:
    """One airfoil section; `place(x, v)` maps chordwise x and thickness offset into the frame."""
    return [place(lead - u * chord, v * chord * thickness) for u, v in AIRFOIL]


def _hexa(c: list[Vec]) -> Mesh:
    """A flat-shaded six-faced solid from 8 corners: bottom 0-3, top 4-7, same winding."""
    faces = [(0, 1, 2, 3), (7, 6, 5, 4), (0, 4, 5, 1), (1, 5, 6, 2), (2, 6, 7, 3), (3, 7, 4, 0)]
    pos: list[float] = []
    nor: list[float] = []
    idx: list[int] = []
    for f in faces:
        p = [c[i] for i in f]
        u = [p[1][k] - p[0][k] for k in range(3)]
        v = [p[2][k] - p[0][k] for k in range(3)]
        n = (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])
        ln = math.sqrt(sum(x * x for x in n)) or 1.0
        base = len(pos) // 3
        for q in p:
            pos.extend(q)
            nor.extend(x / ln for x in n)
        idx.extend((base, base + 1, base + 2, base, base + 2, base + 3))
    return pos, nor, idx


def _box(center: Vec, size: Vec) -> Mesh:
    (x, y, z), (sx, sy, sz) = center, (size[0] / 2, size[1] / 2, size[2] / 2)
    return _hexa(
        [
            (x - sx, y - sy, z - sz),
            (x + sx, y - sy, z - sz),
            (x + sx, y - sy, z + sz),
            (x - sx, y - sy, z + sz),
            (x - sx, y + sy, z - sz),
            (x + sx, y + sy, z - sz),
            (x + sx, y + sy, z + sz),
            (x - sx, y + sy, z + sz),
        ]
    )


def _wheel(center: Vec, radius: float, width: float) -> Mesh:
    """A cylinder along z."""
    x, y, z = center
    rings = [
        (z - width / 2, 0.01, 0),
        (z - width / 2, radius, 0),
        (z + width / 2, radius, 0),
        (z + width / 2, 0.01, 0),
    ]
    pos, nor, idx = _lathe(rings, 20)
    # Rotate the x-axis lathe onto z: (x, y, z) -> (z', y, x').
    out_p: list[float] = []
    out_n: list[float] = []
    for i in range(0, len(pos), 3):
        out_p.extend((x + pos[i + 2], y + pos[i + 1], pos[i]))
        out_n.extend((nor[i + 2], nor[i + 1], nor[i]))
    return out_p, out_n, idx


def _wing(side: int) -> list[tuple[Mesh, str]]:
    """Tapered high wing lofted from airfoil sections, slight dihedral; side -1 left, +1 right."""

    def station(t: float) -> list[Vec]:
        z = side * (WING_ROOT_Z + t * (WING_TIP_Z - WING_ROOT_Z))
        y = WING_Y + 0.25 * t  # dihedral
        return _foil(1.6 - 0.6 * t, 2.6 - 1.2 * t, lambda x, v: (x, y + v, z), 1.2)

    skin = _loft([station(t) for t in (0.0, 0.25, 0.5, 0.75, 1.0)])
    boot = _hexa(
        [
            (1.5, WING_Y - 0.12, side * (WING_ROOT_Z + 2.4)),
            (1.3, WING_Y - 0.12, side * (WING_ROOT_Z + 2.4)),
            (0.86, WING_Y + 0.17, side * (WING_TIP_Z - 0.3)),
            (0.99, WING_Y + 0.17, side * (WING_TIP_Z - 0.3)),
            (1.5, WING_Y + 0.26, side * (WING_ROOT_Z + 2.4)),
            (1.3, WING_Y + 0.26, side * (WING_ROOT_Z + 2.4)),
            (0.86, WING_Y + 0.37, side * (WING_TIP_Z - 0.3)),
            (0.99, WING_Y + 0.37, side * (WING_TIP_Z - 0.3)),
        ]
    )
    return [(skin, "paint"), (boot, "boot")]


def _engine(side: int) -> list[tuple[Mesh, str]]:
    z = side * ENGINE_Z
    nacelle = _lathe(
        [
            (4.6, 0.15, ENGINE_Y),
            (4.4, 0.5, ENGINE_Y),
            (3.6, 0.62, ENGINE_Y),
            (0.5, 0.6, ENGINE_Y + 0.05),
            (-2.2, 0.3, ENGINE_Y + 0.25),
            (-2.6, 0.05, ENGINE_Y + 0.3),
        ]
    )
    nacelle = (nacelle[0][:], nacelle[1], nacelle[2])
    for i in range(2, len(nacelle[0]), 3):
        nacelle[0][i] += z
    spinner = _lathe([(5.3, 0.02, ENGINE_Y), (4.9, 0.22, ENGINE_Y), (4.6, 0.3, ENGINE_Y)], 20)
    for i in range(2, len(spinner[0]), 3):
        spinner[0][i] += z
    parts: list[tuple[Mesh, str]] = [(nacelle, "paint"), (spinner, "metal")]
    for b in range(6):
        a = 2 * math.pi * b / 6 + 0.3
        c, s = math.cos(a), math.sin(a)
        r0, r1, w = 0.3, 1.95, 0.13
        px, py = -s * w, c * w  # blade width across the radial direction

        def at(r: float, sign: float, dx: float, c=c, s=s, px=px, py=py) -> Vec:
            return (4.75 + dx, ENGINE_Y + s * r + sign * py, z + c * r + sign * px)

        parts.append(
            (
                _hexa(
                    [
                        at(r0, -1, -0.03),
                        at(r1, -1, -0.03),
                        at(r1, 1, -0.03),
                        at(r0, 1, -0.03),
                        at(r0, -1, 0.03),
                        at(r1, -1, 0.03),
                        at(r1, 1, 0.03),
                        at(r0, 1, 0.03),
                    ]
                ),
                "metal",
            )
        )
    return parts


def _gear() -> list[tuple[Mesh, str]]:
    parts: list[tuple[Mesh, str]] = []
    for side in (-1, 1):
        z = side * ENGINE_Z
        parts.append((_box((-0.2, 1.55, z), (0.22, 2.1, 0.22)), "metal"))
        for dz in (-0.28, 0.28):
            parts.append((_wheel((-0.2, 0.45, z + dz), 0.45, 0.3), "tyre"))
    parts.append((_box((8.6, 0.85, 0), (0.16, 1.2, 0.16)), "metal"))
    for dz in (-0.17, 0.17):
        parts.append((_wheel((8.6, 0.32, dz), 0.32, 0.2), "tyre"))
    return parts


def _fuselage_rings(x0: float, x1: float) -> list[tuple[float, float, float]]:
    """Fuselage profile between x1 (aft) and x0 (forward), tail swept up."""
    profile = [
        (TAIL_X, 0.1, 3.3),
        (-10.4, 0.4, 3.15),
        (-8.5, 0.85, 2.85),
        (-6.0, 1.25, 2.5),
        (-4.0, FUSE_R, FUSE_Y),
        (7.0, FUSE_R, FUSE_Y),
        (8.4, 1.28, FUSE_Y),
        (9.6, 1.08, 2.3),
        (10.6, 0.72, 2.2),
        (11.2, 0.35, 2.15),
        (NOSE_X, 0.05, 2.1),
    ]
    return [p for p in profile if x1 <= p[0] <= x0]


def aircraft() -> dict[str, list[tuple[Mesh, str]]]:
    zones: dict[str, list[tuple[Mesh, str]]] = {z: [] for z in ZONES}
    zones["nose"] += [(_lathe(_fuselage_rings(NOSE_X, 7.0), 48), "paint")]
    zones["nose"] += [
        (
            _hexa(
                [
                    (9.35, 2.95, -0.95),
                    (10.25, 2.75, -0.62),
                    (10.25, 2.75, 0.62),
                    (9.35, 2.95, 0.95),
                    (9.25, 3.28, -0.85),
                    (10.05, 3.02, -0.5),
                    (10.05, 3.02, 0.5),
                    (9.25, 3.28, 0.85),
                ]
            ),
            "glass",
        )
    ]
    zones["fuselage"] += [
        (_lathe(_fuselage_rings(7.0, -6.0), 48), "paint"),
        (_box((0.5, 1.2, 0), (9.0, 0.25, 1.6)), "belly"),
    ]
    for i in range(12):
        for side in (-1, 1):
            zones["fuselage"].append(
                (skin_patch(6.0 - i * 0.85, 0.32, FUSE_R, FUSE_Y, 2.75, 0.4, side), "glass")
            )
    zones["fuselage"].append(
        (skin_patch(6.6, 0.8, FUSE_R, FUSE_Y, 2.3, 1.6, -1), "belly")
    )  # forward door
    zones["tail"] += [(_lathe(_fuselage_rings(-6.0, TAIL_X), 48), "paint")]

    def fin(h: float) -> list[Vec]:  # the section lies on its side: thickness runs along z
        y = 3.45 + h * 3.9
        return _foil(-6.6 - 3.0 * h, 3.8 - 2.4 * h, lambda x, v: (x, y, v), 1.0)

    zones["tail"].append((_loft([fin(h) for h in (0.0, 0.35, 0.7, 1.0)]), "accent"))
    for side in (-1, 1):

        def stab(t: float, side: int = side) -> list[Vec]:
            z = side * (0.15 + t * 3.75)
            return _foil(-9.45 - 0.6 * t, 1.75 - 0.8 * t, lambda x, v: (x, 7.38 + v, z), 1.0)

        zones["tail"].append((_loft([stab(t) for t in (0.0, 0.5, 1.0)]), "paint"))
    # Livery stripe along both sides, under the windows.
    stripe = _fuselage_rings(9.0, -8.5)
    for a0, a1 in ((-0.32, -0.2), (math.pi + 0.2, math.pi + 0.32)):
        zones["fuselage"].append(
            (
                _lathe_part(
                    [(x, r + 0.012, cy) for x, r, cy in stripe if -6.0 <= x <= 7.0], a0, a1
                ),
                "accent",
            )
        )
        zones["tail"].append(
            (
                _lathe_part([(x, r + 0.012, cy) for x, r, cy in stripe if x <= -6.0], a0, a1),
                "accent",
            )
        )
        zones["nose"].append(
            (_lathe_part([(x, r + 0.012, cy) for x, r, cy in stripe if x >= 7.0], a0, a1), "accent")
        )
    zones["left_wing"] += _wing(-1)
    zones["right_wing"] += _wing(1)
    zones["left_engine"] += _engine(-1)
    zones["right_engine"] += _engine(1)
    zones["landing_gear"] += _gear()
    return zones


# Where each component sits, by name, in the aircraft frame.
ANCHORS: dict[str, Vec] = {
    "Air conditioning pack 1": (-3.5, 1.4, -0.6),
    "Air conditioning pack 2": (-3.5, 1.4, 0.6),
    "Autopilot computer": (8.0, 2.0, 0.4),
    "VHF radio 1": (6.5, 1.6, -0.5),
    "VHF radio 2": (6.5, 1.6, 0.5),
    "DC generator 1": (2.5, ENGINE_Y, -ENGINE_Z),
    "DC generator 2": (2.5, ENGINE_Y, ENGINE_Z),
    "Main battery": (9.0, 1.9, 0.6),
    "Aileron actuator": (-0.2, WING_Y + 0.24, 10.5),
    "Elevator actuator": (-10.6, 7.3, 2.0),
    "Rudder actuator": (-10.4, 5.5, 0.0),
    "Pitch trim actuator": (-10.6, 7.3, -2.0),
    "Fuel boost pump L": (0.6, WING_Y + 0.08, -6.0),
    "Fuel boost pump R": (0.6, WING_Y + 0.08, 6.0),
    "Hydraulic pump 1": (1.5, ENGINE_Y - 0.3, -ENGINE_Z),
    "Hydraulic pump 2": (1.5, ENGINE_Y - 0.3, ENGINE_Z),
    "Standby hydraulic pump": (-1.0, 1.3, 0.0),
    "Wing de-ice boots": (1.3, WING_Y + 0.15, -7.0),
    "Propeller de-ice": (4.75, ENGINE_Y + 1.0, ENGINE_Z),
    "Windshield heat": (9.8, 3.0, 0.0),
    "Main gear L": (-0.2, 1.6, -ENGINE_Z),
    "Main gear R": (-0.2, 1.6, ENGINE_Z),
    "Nose gear": (8.6, 0.9, 0.0),
    "Nose steering actuator": (8.6, 1.3, 0.15),
    "GPS receiver 1": (3.0, 3.8, -0.3),
    "GPS receiver 2": (3.0, 3.8, 0.3),
    "Air data computer 1": (8.6, 1.9, -0.6),
    "Air data computer 2": (8.6, 1.9, 0.6),
    "Weather radar": (11.3, 2.15, 0.0),
    "Auxiliary power unit": (-10.6, 3.2, 0.0),
    "Fuselage structure": (0.0, FUSE_Y + FUSE_R, 0.0),
    "Left wing structure": (0.0, WING_Y + 0.18, -7.0),
    "Right wing structure": (0.0, WING_Y + 0.18, 7.0),
    "Empennage structure": (-10.2, 6.0, 0.0),
    "Propeller 1": (4.75, ENGINE_Y + 1.2, -ENGINE_Z),
    "Propeller 2": (4.75, ENGINE_Y + 1.2, ENGINE_Z),
    "Engine 1": (1.5, ENGINE_Y + 0.6, -ENGINE_Z),
    "Engine 2": (1.5, ENGINE_Y + 0.6, ENGINE_Z),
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
        return fuselage_at(rng.uniform(8.0, 10.8))
    if zone == "fuselage":
        return fuselage_at(rng.uniform(-5.5, 7.0))
    if zone == "tail":
        if rng.random() < 0.5:
            h = rng.uniform(0.1, 0.9)  # on the fin's side skin
            lead, chord = -6.6 - 3.0 * h, 3.8 - 2.4 * h
            side = rng.choice((-1, 1))
            return (lead - rng.uniform(0.15, 0.6) * chord, 3.45 + 3.9 * h, side * 0.07 * chord)
        return fuselage_at(rng.uniform(-9.5, -6.2))
    if zone in ("left_wing", "right_wing"):
        side = -1 if zone == "left_wing" else 1
        t = rng.uniform(0.15, 0.95)
        lead, chord = 1.6 - 0.6 * t, 2.6 - 1.2 * t
        x = lead - rng.uniform(0.1, 0.7) * chord
        skin = 0.085 * chord if rng.random() < 0.6 else -0.035 * chord  # upper or lower surface
        return (
            round(x, 3),
            WING_Y + 0.25 * t + skin,
            side * (WING_ROOT_Z + t * (WING_TIP_Z - WING_ROOT_Z)),
        )
    if zone in ("left_engine", "right_engine"):
        side = -1 if zone == "left_engine" else 1
        a = rng.uniform(0, 2 * math.pi)
        return (
            rng.uniform(0.5, 3.8),
            ENGINE_Y + 0.62 * math.sin(a),
            side * ENGINE_Z + 0.62 * math.cos(a),
        )
    side = rng.choice((-1, 1))
    if rng.random() < 0.3:
        return (8.6, rng.uniform(0.4, 1.3), 0.12)
    return (-0.2, rng.uniform(0.5, 2.4), side * ENGINE_Z + 0.12)


def write_glb(path: Path, zones: dict[str, list[tuple[Mesh, str]]]) -> None:
    bin_parts: list[bytes] = []
    views: list[dict] = []
    accessors: list[dict] = []
    materials = [
        {"name": n, "doubleSided": True, "pbrMetallicRoughness": m} for n, m in MATERIALS.items()
    ]
    mat_index = {n: i for i, n in enumerate(MATERIALS)}
    meshes: list[dict] = []
    nodes: list[dict] = []
    offset = 0

    def view(data: bytes, target: int) -> int:
        nonlocal offset
        data += b"\x00" * (-len(data) % 4)
        views.append({"buffer": 0, "byteOffset": offset, "byteLength": len(data), "target": target})
        bin_parts.append(data)
        offset += len(data)
        return len(views) - 1

    for zone, parts in zones.items():
        groups: dict[str, list[Mesh]] = {}
        for mesh, material in parts:
            groups.setdefault(material, []).append(mesh)
        primitives = []
        for material, group in groups.items():
            pos: list[float] = []
            nor: list[float] = []
            idx: list[int] = []
            for p, n, i in group:
                base = len(pos) // 3
                pos.extend(p)
                nor.extend(n)
                idx.extend(base + k for k in i)
            xs, ys, zs = pos[0::3], pos[1::3], pos[2::3]
            accessors.append(
                {
                    "bufferView": view(struct.pack(f"<{len(pos)}f", *pos), 34962),
                    "componentType": 5126,
                    "count": len(xs),
                    "type": "VEC3",
                    "min": [min(xs), min(ys), min(zs)],
                    "max": [max(xs), max(ys), max(zs)],
                }
            )
            accessors.append(
                {
                    "bufferView": view(struct.pack(f"<{len(nor)}f", *nor), 34962),
                    "componentType": 5126,
                    "count": len(xs),
                    "type": "VEC3",
                }
            )
            accessors.append(
                {
                    "bufferView": view(struct.pack(f"<{len(idx)}I", *idx), 34963),
                    "componentType": 5125,
                    "count": len(idx),
                    "type": "SCALAR",
                }
            )
            primitives.append(
                {
                    "attributes": {"POSITION": len(accessors) - 3, "NORMAL": len(accessors) - 2},
                    "indices": len(accessors) - 1,
                    "material": mat_index[material],
                }
            )
        meshes.append({"name": zone, "primitives": primitives})
        nodes.append({"name": zone, "mesh": len(meshes) - 1, "extras": {"zone": ZONES[zone]}})

    binary = b"".join(bin_parts)
    gltf = {
        "asset": {"version": "2.0", "generator": "henosis example seed"},
        "scene": 0,
        "scenes": [{"nodes": list(range(len(nodes)))}],
        "nodes": nodes,
        "meshes": meshes,
        "materials": materials,
        "accessors": accessors,
        "bufferViews": views,
        "buffers": [{"byteLength": len(binary)}],
    }
    js = json.dumps(gltf, separators=(",", ":")).encode()
    js += b" " * (-len(js) % 4)
    total = 12 + 8 + len(js) + 8 + len(binary)
    with path.open("wb") as f:
        f.write(struct.pack("<III", 0x46546C67, 2, total))
        f.write(struct.pack("<II", len(js), 0x4E4F534A))
        f.write(js)
        f.write(struct.pack("<II", len(binary), 0x004E4942))
        f.write(binary)


def generate(models_dir: Path) -> None:
    models_dir.mkdir(parents=True, exist_ok=True)
    write_glb(models_dir / "aircraft.glb", aircraft())
