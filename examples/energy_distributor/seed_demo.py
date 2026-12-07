#!/usr/bin/env python
"""Generates data/assets.db (SQLite) and data/observations/*.parquet for the
energy_distributor demo — the stand-in "existing systems" (an asset register
and a SCADA/AMI historian) that henosis.yaml's `network_gis` and `scada_historian`
connections point at.

The network is built programmatically from a deterministic RNG as a connected
electrical SUPPLY CHAIN, so one story runs end to end:

    ServiceArea ─contains─ ZoneSubstation ─feeds─ Feeder
                                                     │ feeds
                                     DistributionTransformer
                                                     │ feeds
                                            ConnectionPoint (NMI + rooftop PV)

`feeds` is a single kind:network relationship reused at every tier (exactly
like halcyon_basin's well→pipeline→plant chain), so ONE traverse of `feeds`
from a Feeder returns every DistributionTransformer and ConnectionPoint it
serves — "what's behind the bottleneck." The Feeder is the hero type: its two
derived ratios (thermal utilisation and PV voltage headroom) are the SA twist,
so the same feeder can be constrained at midday for PV export and again at the
evening peak for import.

Rows still carry *legacy* column names where a model declares an `expr:`
transform (transformers.rating_kva, transformers.status_code) — the whole
point of those transforms.

Re-run freely: `data/` is rebuilt from scratch every time (gitignored). Only
sqlite3 + duckdb (already a henosis dependency, used here purely to write
Parquet) are needed.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import shutil
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb

from henosis.cli.progress import Phase, phase

HERE = Path(__file__).parent
DATA_DIR = HERE / "data"
OBSERVATION_DAYS = 120  # daily series (transformers, DT loading)
FEEDER_INTRADAY_DAYS = 14  # hourly series so the diurnal PV/demand shape shows

# Greater Adelaide + SA regional. Each service area is a rectangular boundary;
# substations are placed inside it, feeders drawn as lines leaving the
# substation, distribution transformers hung off the feeders, connection
# points clustered around each distribution transformer.
SERVICE_AREAS = [
    {
        "code": "metro-north",
        "name": "Metropolitan North",
        "network_class": "metropolitan",
        "established_year": 1956,
        "bbox": (138.56, -34.90, 138.72, -34.80),  # (min_lon, min_lat, max_lon, max_lat)
        "target_saidi_min": 110.0,
        "target_saifi": 1.15,
        "feeder_category": "urban",
        "substations": ["Enfield", "Prospect", "Parafield", "Salisbury"],
    },
    {
        "code": "metro-south",
        "name": "Metropolitan South",
        "network_class": "metropolitan",
        "established_year": 1961,
        "bbox": (138.50, -35.08, 138.70, -34.98),
        "target_saidi_min": 110.0,
        "target_saifi": 1.15,
        "feeder_category": "urban",
        "substations": ["Marion", "Morphett", "Reynella", "Hallett Cove"],
    },
    {
        "code": "metro-east",
        "name": "Metropolitan East",
        "network_class": "metropolitan",
        "established_year": 1959,
        "bbox": (138.64, -34.95, 138.78, -34.85),
        "target_saidi_min": 110.0,
        "target_saifi": 1.15,
        "feeder_category": "urban",
        "substations": ["Norwood", "Magill", "Campbelltown"],
    },
    {
        "code": "metro-west",
        "name": "Metropolitan West",
        "network_class": "metropolitan",
        "established_year": 1963,
        "bbox": (138.46, -34.96, 138.58, -34.86),
        "target_saidi_min": 110.0,
        "target_saifi": 1.15,
        "feeder_category": "urban",
        "substations": ["Woodville", "Port Adelaide", "Henley"],
    },
    {
        "code": "hills",
        "name": "Adelaide Hills",
        "network_class": "rural",
        "established_year": 1972,
        "bbox": (138.72, -35.02, 138.90, -34.90),
        "target_saidi_min": 200.0,
        "target_saifi": 1.65,
        "feeder_category": "rural_short",
        "substations": ["Stirling", "Mount Barker", "Woodside"],
    },
    {
        "code": "barossa",
        "name": "Barossa Valley",
        "network_class": "regional",
        "established_year": 1968,
        "bbox": (138.88, -34.62, 139.06, -34.48),
        "target_saidi_min": 200.0,
        "target_saifi": 1.65,
        "feeder_category": "rural_short",
        "substations": ["Nuriootpa", "Tanunda", "Angaston"],
    },
    {
        "code": "fleurieu",
        "name": "Fleurieu Peninsula",
        "network_class": "regional",
        "established_year": 1975,
        "bbox": (138.44, -35.42, 138.66, -35.28),
        "target_saidi_min": 290.0,
        "target_saifi": 1.75,
        "feeder_category": "rural_long",
        "substations": ["Victor Harbor", "Goolwa", "Yankalilla"],
    },
]

SUBSTATION_KINDS = [
    # (substation_type, voltage_level_kv)
    ("zone", "66"),
    ("zone", "33"),
    ("distribution", "11"),
    ("switching", "33"),
]
COOLING_TYPES = ["ONAN", "ONAF", "OFAF", "ODAF"]
CUSTOMER_CLASSES = ["residential", "residential", "residential", "commercial", "industrial"]
DT_MOUNTINGS = ["pole", "pole", "pad", "ground"]

# A few power transformers deliberately run warm/hot so health_index spreads
# across ok / warning / critical once derived_from evaluates the telemetry.
STRESS_BASES = {
    #        oil_base, oil_trend/day, load_base
    "normal": (52.0, 0.0, 68.0),
    "warm": (62.0, 0.03, 82.0),
    "hot": (72.0, 0.16, 96.0),
}

# Feeder constraint regimes — the SA twist. `thermal` feeders run their load
# current near the conductor's thermal rating (constrained at the evening
# import peak); `voltage` feeders sit in high-rooftop-PV pockets where midday
# export lifts voltage toward the 253 V ceiling (constrained at midday); a few
# are `normal`. The intraday generator shapes both curves; the numbers below
# set where the *latest* snapshot lands, which is what the derived ratios read.
FEEDER_REGIMES = ["thermal", "voltage", "normal", "normal", "voltage"]
NOMINAL_VOLTAGE_V = 230.0
UPPER_VOLTAGE_V = 253.0  # AS 60038 nominal +10% — the statutory ceiling


def _sql_type(value: object) -> str:
    if isinstance(value, bool) or isinstance(value, int):
        return "INTEGER"
    if isinstance(value, float):
        return "REAL"
    return "TEXT"


def _create_and_insert(con: sqlite3.Connection, table: str, rows: list[dict]) -> None:
    if not rows:
        return
    cols = list(rows[0].keys())
    col_defs = ", ".join(f"{c} {_sql_type(rows[0][c])}" for c in cols)
    con.execute(f"CREATE TABLE {table} ({col_defs})")
    placeholders = ", ".join("?" for _ in cols)
    con.executemany(
        f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({placeholders})",
        [tuple(r[c] for c in cols) for r in rows],
    )


def _point(lon: float, lat: float) -> str:
    return json.dumps({"type": "Point", "coordinates": [round(lon, 6), round(lat, 6)]})


def _polygon(bbox: tuple[float, float, float, float]) -> str:
    min_lon, min_lat, max_lon, max_lat = bbox
    ring = [
        [min_lon, min_lat],
        [max_lon, min_lat],
        [max_lon, max_lat],
        [min_lon, max_lat],
        [min_lon, min_lat],
    ]
    return json.dumps({"type": "Polygon", "coordinates": [ring]})


def _linestring(coords: list[tuple[float, float]]) -> str:
    return json.dumps(
        {"type": "LineString", "coordinates": [[round(x, 6), round(y, 6)] for x, y in coords]}
    )


def _synthetic_series(
    rng: random.Random,
    base: float,
    trend_per_day: float,
    noise: float,
    days: int,
    floor: float = 0.0,
) -> list[tuple[datetime, float]]:
    now = datetime.now(UTC).replace(microsecond=0)
    start = now - timedelta(days=days)
    value = base
    points: list[tuple[datetime, float]] = []
    for i in range(days):
        t = start + timedelta(days=i)
        value = max(floor, value + trend_per_day + rng.uniform(-noise, noise))
        points.append((t, round(value, 3)))
    return points


def _escape_entity_id_for_path(entity_id: str) -> str:
    # `{entity_id}` resolves to e.g. 'transformer:3'; ':' is illegal in an
    # NTFS path component, so substitute ':' -> '_' — the engine's path
    # resolver applies the identical rule on the read side.
    return entity_id.replace(":", "_")


def _write_parquet(
    duck: duckdb.DuckDBPyConnection,
    obs_dir: Path,
    entity_id: str,
    prop: str,
    series: list[tuple[datetime, float]],
) -> None:
    entity_dir = obs_dir / _escape_entity_id_for_path(entity_id)
    entity_dir.mkdir(parents=True, exist_ok=True)
    duck.execute("CREATE TEMP TABLE obs (t TIMESTAMP, v DOUBLE)")
    try:
        duck.executemany("INSERT INTO obs VALUES (?, ?)", series)
        duck.execute(
            f"COPY obs TO '{(entity_dir / f'{prop}.parquet').as_posix()}' (FORMAT PARQUET)"
        )
    finally:
        duck.execute("DROP TABLE obs")


def build_network() -> dict[str, list[dict]]:
    rng = random.Random(7)
    operators = [
        {
            "id": 1,
            "name": "Southern Grid Distribution",
            "abn": "00 000 000 001",
            "operator_type": "dnsp",
        },
        {
            "id": 2,
            "name": "Southern Grid Transmission",
            "abn": "00 000 000 002",
            "operator_type": "tnsp",
        },
    ]

    service_areas: list[dict] = []
    zone_substations: list[dict] = []
    transformers: list[dict] = []
    feeders: list[dict] = []
    dtx: list[dict] = []  # distribution transformers
    connection_points: list[dict] = []

    sub_id = tx_id = fd_id = dt_id = cp_id = 0
    for a_index, area in enumerate(SERVICE_AREAS, start=1):
        min_lon, min_lat, max_lon, max_lat = area["bbox"]
        service_areas.append(
            {
                "id": a_index,
                "code": area["code"],
                "name": area["name"],
                "established_year": area["established_year"],
                "network_class": area["network_class"],
                "target_saidi_min": area["target_saidi_min"],
                "target_saifi": area["target_saifi"],
                "geometry_json": _polygon(area["bbox"]),
                "operator_id": 1,
            }
        )

        for s_local, sub_name in enumerate(area["substations"]):
            sub_id += 1
            # Place substations along the area's diagonal, jittered.
            frac = (s_local + 1) / (len(area["substations"]) + 1)
            s_lon = min_lon + (max_lon - min_lon) * frac + rng.uniform(-0.01, 0.01)
            s_lat = min_lat + (max_lat - min_lat) * frac + rng.uniform(-0.01, 0.01)
            kind_type, kind_kv = rng.choice(SUBSTATION_KINDS)
            status = rng.choices(
                ["energised", "energised", "energised", "maintenance", "fault"], k=1
            )[0]
            code = f"{area['code'].split('-')[0].upper()[:2]}{sub_id:02d}"
            zone_substations.append(
                {
                    "id": sub_id,
                    "name": f"{sub_name} Substation",
                    "code": code,
                    "suburb": sub_name,
                    "voltage_level_kv": kind_kv,
                    "substation_type": kind_type,
                    "capacity_mva": rng.choice([20.0, 33.0, 40.0, 60.0, 90.0]),
                    "commissioned_year": rng.randint(1965, 2015),
                    "geometry_json": _point(s_lon, s_lat),
                    "operational_status": status,
                    "service_area_id": a_index,
                    "operator_id": 1,
                    "operator_valid_from": f"{rng.randint(1998, 2015)}-07-01",
                }
            )

            # 2-4 power transformers per substation (the 3D / health-index story).
            n_tx = rng.randint(2, 4)
            for t_local in range(n_tx):
                tx_id += 1
                stress = rng.choices(["normal", "warm", "hot"], weights=[6, 3, 2], k=1)[0]
                status_code = rng.choices(["IS", "IS", "IS", "IS", "SB", "MNT", "FLT"], k=1)[0]
                rating_mva = rng.choice([5.0, 10.0, 12.5, 20.0, 33.0])
                transformers.append(
                    {
                        "id": tx_id,
                        "name": f"{code} TX{t_local + 1}",
                        "serial_no": f"SN-{2000 + tx_id:04d}",
                        "rating_kva": rating_mva * 1000.0,  # legacy nameplate in kVA
                        "primary_kv": float(kind_kv),
                        "secondary_kv": 11.0 if kind_kv != "11" else 0.415,
                        "cooling_type": rng.choice(COOLING_TYPES),
                        "manufacture_year": rng.randint(1985, 2020),
                        "geometry_json": _point(
                            s_lon + rng.uniform(-0.002, 0.002),
                            s_lat + rng.uniform(-0.002, 0.002),
                        ),
                        "status_code": status_code,
                        "pose_json": (
                            f'{{"position": [{round((t_local - (n_tx - 1) / 2) * 4.0, 2)}, 0, '
                            f"{round(rng.uniform(-0.4, 0.4), 2)}], "
                            f'"rotation": [0, {rng.choice([0, 0, 90, 180])}, 0]}}'
                        ),
                        "zone_substation_id": sub_id,
                        "_stress": stress if status_code == "IS" else None,
                        "_rating_mva": rating_mva,
                    }
                )

            # 2-3 HV feeders leaving the substation — the hero type.
            for f_local in range(rng.randint(2, 3)):
                fd_id += 1
                regime = rng.choice(FEEDER_REGIMES)
                # Metro areas carry more rooftop PV, so voltage-constrained
                # feeders concentrate there — the real SA pattern.
                if area["network_class"] == "metropolitan" and rng.random() < 0.35:
                    regime = "voltage"
                end_lon = s_lon + 0.03 * (1 if f_local % 2 == 0 else -1)
                end_lat = s_lat + rng.uniform(-0.02, 0.02)
                mid_lon = (s_lon + end_lon) / 2 + rng.uniform(-0.005, 0.005)
                mid_lat = (s_lat + end_lat) / 2 + rng.uniform(-0.005, 0.005)
                thermal_rating_a = rng.choice([200.0, 300.0, 400.0, 600.0])
                op_status = rng.choices(
                    ["normal", "normal", "normal", "derated", "abnormal", "isolated"],
                    weights=[6, 6, 6, 2, 1, 1],
                    k=1,
                )[0]
                feeders.append(
                    {
                        "id": fd_id,
                        "name": f"{code} Feeder {f_local + 1}",
                        "code": f"{code}-F{f_local + 1}",
                        "voltage_kv": rng.choice(["33", "22", "11"]),
                        "thermal_rating_a": thermal_rating_a,
                        "installed_year": rng.randint(1970, 2019),
                        "category": area["feeder_category"],
                        "customers": _feeder_customers(fd_id, area["feeder_category"]),
                        "geometry_json": _linestring(
                            [(s_lon, s_lat), (mid_lon, mid_lat), (end_lon, end_lat)]
                        ),
                        "operational_status": op_status,
                        "zone_substation_id": sub_id,
                        "service_area_id": a_index,
                        "_regime": regime,
                        "_thermal_rating_a": thermal_rating_a,
                        "_pv_area": area["network_class"] == "metropolitan",
                        "_end": (end_lon, end_lat),
                        "_start": (s_lon, s_lat),
                    }
                )

                # 2-4 distribution transformers hung along the feeder.
                n_dt = rng.randint(2, 4)
                for d_local in range(n_dt):
                    dt_id += 1
                    t = (d_local + 1) / (n_dt + 1)
                    d_lon = s_lon + (end_lon - s_lon) * t + rng.uniform(-0.002, 0.002)
                    d_lat = s_lat + (end_lat - s_lat) * t + rng.uniform(-0.002, 0.002)
                    rating_kva = rng.choice([100.0, 200.0, 315.0, 500.0])
                    dtx.append(
                        {
                            "id": dt_id,
                            "name": f"DTx {code}-{f_local + 1}-{d_local + 1}",
                            "code": f"DT-{dt_id:04d}",
                            "rating_kva": rating_kva,
                            "mounting": rng.choice(DT_MOUNTINGS),
                            "installed_year": rng.randint(1975, 2022),
                            "geometry_json": _point(d_lon, d_lat),
                            "operational_status": rng.choices(
                                [
                                    "in_service",
                                    "in_service",
                                    "in_service",
                                    "overloaded",
                                    "maintenance",
                                ],
                                k=1,
                            )[0],
                            "feeder_id": fd_id,
                            "_rating_kva": rating_kva,
                            # PV-heavy pockets sit on voltage-regime feeders.
                            "_pv_heavy": regime == "voltage",
                        }
                    )

                    # 2-5 connection points (NMIs) behind each DT.
                    n_cp = rng.randint(2, 5)
                    for _ in range(n_cp):
                        cp_id += 1
                        klass = rng.choice(CUSTOMER_CLASSES)
                        # Residential rooftop PV is dense in metro; commercial /
                        # industrial sites carry larger systems + some batteries.
                        if klass == "residential":
                            pv = (
                                rng.choice([0.0, 0.0, 5.0, 6.6, 6.6, 10.0])
                                if dtx[-1]["_pv_heavy"]
                                else rng.choice([0.0, 0.0, 0.0, 5.0, 6.6])
                            )
                            batt = rng.choice([0.0, 0.0, 0.0, 0.0, 13.5]) * (1 if pv else 0)
                        elif klass == "commercial":
                            pv = rng.choice([0.0, 30.0, 50.0, 100.0])
                            batt = rng.choice([0.0, 0.0, 30.0]) * (1 if pv else 0)
                        else:  # industrial
                            pv = rng.choice([0.0, 100.0, 250.0])
                            batt = rng.choice([0.0, 0.0, 100.0])
                        connection_points.append(
                            {
                                "id": cp_id,
                                "nmi": f"200{cp_id:07d}",  # 10-digit NMI-shaped id
                                "customer_class": klass,
                                "pv_capacity_kw": pv,
                                "battery_capacity_kwh": batt,
                                "supply_phase": rng.choice(["single", "single", "three"]),
                                "geometry_json": _point(
                                    d_lon + rng.uniform(-0.001, 0.001),
                                    d_lat + rng.uniform(-0.001, 0.001),
                                ),
                                "distribution_transformer_id": dt_id,
                            }
                        )

    defects = _build_defects(rng, transformers, feeders, dtx)
    outages = _build_outages(rng, feeders, connection_points)

    return {
        "operators": operators,
        "service_areas": service_areas,
        "zone_substations": zone_substations,
        "transformers": transformers,
        "feeders": feeders,
        "distribution_transformers": dtx,
        "connection_points": connection_points,
        "defects": defects,
        "outages": outages,
    }


# Inspection findings — polymorphic across the asset base (a Transformer, a
# Feeder, or a DistributionTransformer). asset_id is the fully-qualified id
# backing Defect.asset; the per-type raw columns back each asset's reverse
# `defects` edge (null unless the defect sits on that type). Only Transformer
# defects carry a local-frame [x,y,z] geometry (positioned on the 3D model);
# Feeder / DT defects have no geometry (they never render on the model widget).
_TX_DEFECTS = [
    ("corrosion", "Corrosion on radiator bank"),
    ("oil_leak", "Oil weep at drain valve"),
    ("hotspot", "Thermal hotspot on LV bushing"),
    ("crack", "Cracked HV bushing porcelain"),
    ("loose_fixing", "Loose conservator bracket bolt"),
    ("partial_discharge", "Partial discharge at cable box"),
]
_LINE_DEFECTS = [
    ("vegetation", "Vegetation encroachment on span"),
    ("corrosion", "Corroded pole-top crossarm fitting"),
    ("crack", "Cracked pin insulator"),
    ("loose_fixing", "Loose stay-wire termination"),
]


def _tx_face_point(rng: random.Random) -> str:
    face = rng.choice(["x", "-x", "z", "-z", "top"])
    if face == "top":
        x, y, z = rng.uniform(-0.5, 0.5), rng.uniform(0.85, 1.1), rng.uniform(-0.4, 0.4)
    elif face in ("x", "-x"):
        x = 0.7 if face == "x" else -0.7
        y, z = rng.uniform(0.05, 0.55), rng.uniform(-0.6, 0.6)
    else:
        z = 0.7 if face == "z" else -0.7
        x, y = rng.uniform(-0.6, 0.6), rng.uniform(0.05, 0.55)
    return f'{{"type":"Point","coordinates":[{round(x, 3)},{round(y, 3)},{round(z, 3)}]}}'


def _defect_row(d_id, name, kind, severity, status, geometry, asset_type, raw_id):
    return {
        "id": d_id,
        "name": name,
        "defect_type": kind,
        "occurred_at": None,  # set by caller
        "severity": severity,
        "status": status,
        "geometry_json": geometry,
        "asset_id": f"{asset_type}:{raw_id}",
        "transformer_id": raw_id if asset_type == "transformer" else None,
        "feeder_id": raw_id if asset_type == "feeder" else None,
        "distribution_transformer_id": raw_id if asset_type == "distribution_transformer" else None,
    }


def _copy_defect_photos(defects: list[dict], photos_dir: Path) -> None:
    """One inspection photo per defect, by defect type, from assets/photos/
    (Wikimedia Commons stand-ins; see assets/photos/ATTRIBUTION.md). Named like
    the `photo` document's path_template: photos/defect_<id>.jpg."""
    source = Path(__file__).resolve().parent / "assets" / "photos"
    photos_dir.mkdir(parents=True, exist_ok=True)
    for defect in defects:
        photo = source / f"{defect['defect_type']}.jpg"
        if photo.is_file():
            shutil.copyfile(photo, photos_dir / f"defect_{defect['id']}.jpg")


def _build_defects(rng, transformers, feeders, dtx) -> list[dict]:
    defects: list[dict] = []
    d_id = 0

    def _occurred() -> str:
        return (
            f"2026-{rng.randint(1, 6):02d}-{rng.randint(1, 28):02d}"
            f"T{rng.randint(6, 17):02d}:{rng.choice(['00', '15', '30', '45'])}:00"
        )

    # Transformer defects — local-frame 3D markers. A hot unit always carries
    # at least one critical, open finding (the material the raise_work_order
    # closed loop needs).
    for tx in transformers:
        if tx["status_code"] not in ("IS", "MNT"):
            continue
        is_hot = tx.get("_stress") == "hot"
        if not is_hot and rng.random() > 0.55:
            continue
        for i in range(rng.randint(2, 4) if is_hot else rng.randint(1, 2)):
            d_id += 1
            if is_hot and i == 0:
                kind, label = "hotspot", "Thermal hotspot on LV bushing"
                severity, status = "critical", "open"
            else:
                kind, label = rng.choice(_TX_DEFECTS)
                severity = rng.choices(["info", "warning", "critical"], weights=[3, 4, 2], k=1)[0]
                status = rng.choices(["open", "monitoring", "resolved"], weights=[4, 3, 1], k=1)[0]
            row = _defect_row(
                d_id,
                f"{tx['name']} — {label} #{d_id}",
                kind,
                severity,
                status,
                _tx_face_point(rng),
                "transformer",
                tx["id"],
            )
            row["occurred_at"] = _occurred()
            defects.append(row)

    # Feeder defects — line/span findings, no geometry. Derated/abnormal
    # feeders are the ones most likely to carry an open critical finding.
    for fd in feeders:
        stressed = fd["operational_status"] in ("derated", "abnormal", "isolated")
        if not stressed and rng.random() > 0.3:
            continue
        for i in range(rng.randint(1, 2)):
            d_id += 1
            kind, label = rng.choice(_LINE_DEFECTS)
            if stressed and i == 0:
                severity, status = "critical", "open"
            else:
                severity = rng.choices(["info", "warning", "critical"], weights=[3, 3, 2], k=1)[0]
                status = rng.choices(["open", "monitoring", "resolved"], weights=[4, 2, 1], k=1)[0]
            row = _defect_row(
                d_id,
                f"{fd['name']} — {label} #{d_id}",
                kind,
                severity,
                status,
                None,
                "feeder",
                fd["id"],
            )
            row["occurred_at"] = _occurred()
            defects.append(row)

    # A scattering of distribution-transformer defects.
    for dt in dtx:
        if rng.random() > 0.18:
            continue
        d_id += 1
        kind, label = rng.choice(_LINE_DEFECTS)
        severity = rng.choices(["info", "warning", "critical"], weights=[4, 3, 1], k=1)[0]
        status = rng.choices(["open", "monitoring", "resolved"], weights=[4, 2, 1], k=1)[0]
        row = _defect_row(
            d_id,
            f"{dt['name']} — {label} #{d_id}",
            kind,
            severity,
            status,
            None,
            "distribution_transformer",
            dt["id"],
        )
        row["occurred_at"] = _occurred()
        defects.append(row)

    return defects


# Reliability calibrated to a typical Australian distributor's published 2025/26 performance:
# normalised unplanned SAIDI/SAIFI by ESCOSA feeder category (Table 1) and minutes by cause
# (weather incl. unknown 86, equipment failure 52, other 22 of ~160).
_CATEGORY = {
    # category: (customers per feeder, unplanned SAIFI, CAIDI minutes)
    "cbd": ((800, 1_500), 0.08, 111),
    "urban": ((1_800, 3_200), 0.93, 118),
    "rural_short": ((900, 1_800), 1.29, 141),
    "rural_long": ((300, 900), 1.87, 199),
}
_UNPLANNED_CAUSES = [
    ("storm", 0.36),
    ("vegetation", 0.12),
    ("equipment_failure", 0.36),
    ("third_party", 0.09),
    ("animal", 0.07),
]
_FY_START = datetime(2025, 7, 1, tzinfo=UTC)
_FY_DAYS = 365


def _feeder_customers(feeder_id: int, category: str) -> int:
    lo, hi = _CATEGORY[category][0]
    return random.Random(5_000 + feeder_id).randint(lo, hi)


def _outage_start(rng: random.Random, cause: str) -> datetime:
    """Weather outages cluster in winter storms and summer heat; the rest are spread evenly."""
    while True:
        day = rng.randrange(_FY_DAYS)
        month = (_FY_START + timedelta(days=day)).month
        weight = 1.0
        if cause in ("storm", "vegetation"):
            weight = 1.8 if month in (6, 7, 8) else 1.3 if month in (12, 1, 2) else 0.6
        if rng.random() < weight / 1.8:
            return _FY_START + timedelta(
                days=day, hours=rng.randint(0, 23), minutes=rng.choice([0, 15, 30, 45])
            )


def _build_outages(rng, feeders, connection_points) -> list[dict]:
    """A financial year of outages per feeder. Unplanned frequency and duration follow the
    category's SAIFI and CAIDI, so each area's SAIDI lands near the published figures."""
    rng = random.Random(632)  # own stream: the network above stays unchanged
    outages: list[dict] = []
    for fd in feeders:
        _, saifi, caidi = _CATEGORY[fd["category"]]
        customers = fd["customers"]
        mean_share = 0.4  # an outage takes out part of the feeder after sectionalising
        n_unplanned = _poisson(rng, saifi / mean_share)
        events = [
            (
                rng.choices([c for c, _ in _UNPLANNED_CAUSES], [w for _, w in _UNPLANNED_CAUSES])[
                    0
                ],
                False,
            )
            for _ in range(n_unplanned)
        ]
        events += [("planned_maintenance", True) for _ in range(_poisson(rng, 0.6))]
        for cause, planned in events:
            share = (
                rng.uniform(0.03, 0.25) if planned else min(1.0, rng.expovariate(1 / mean_share))
            )
            affected = max(1, round(customers * share))
            mean_min = 300 if planned else caidi * (1.25 if cause == "storm" else 0.95)
            duration = max(4, round(rng.lognormvariate(math.log(mean_min) - 0.18, 0.6)))
            start = _outage_start(rng, cause)
            outages.append(
                {
                    "cause": cause,
                    "planned": planned,
                    "start": start,
                    "duration_min": duration,
                    "customers_affected": affected,
                    "feeder_id": fd["id"],
                }
            )
    outages.sort(key=lambda o: o["start"])
    rows = []
    for n, o in enumerate(outages, start=1):
        end = o["start"] + timedelta(minutes=o["duration_min"])
        rows.append(
            {
                "id": n,
                "outage_no": f"OUT-{o['start']:%y%m}-{n:04d}",
                "outage_type": "planned" if o["planned"] else "unplanned",
                "cause": o["cause"],
                "status": "restored",
                "started_at": o["start"].replace(microsecond=0).isoformat(),
                "ended_at": end.replace(microsecond=0).isoformat(),
                "duration_min": o["duration_min"],
                "customers_affected": o["customers_affected"],
                "customer_minutes_lost": o["customers_affected"] * o["duration_min"],
                "feeder_id": o["feeder_id"],
            }
        )
    return rows


def _poisson(rng: random.Random, lam: float) -> int:
    k, p, limit = 0, 1.0, math.exp(-lam)
    while True:
        p *= rng.random()
        if p <= limit:
            return k
        k += 1


# ---- observation generators -------------------------------------------------


def _generate_transformer_observations(
    duck: duckdb.DuckDBPyConnection, obs_dir: Path, transformers: list[dict], step: Phase
) -> None:
    rng = random.Random(21)
    # Filtered up front rather than skipped in the loop, so the progress count
    # has a total. Unmonitored units drew no random numbers either way, so the
    # generated series are unchanged.
    monitored = [tx for tx in transformers if tx.get("_stress") is not None]
    for done, tx in enumerate(monitored, start=1):
        step.count(done, len(monitored), "transformers")
        oil_base, oil_trend, load_base = STRESS_BASES[tx["_stress"]]
        entity_id = f"transformer:{tx['id']}"
        oil = _synthetic_series(rng, oil_base, oil_trend, 2.0, OBSERVATION_DAYS, floor=20.0)
        winding = [(t, round(v + rng.uniform(8, 14), 3)) for t, v in oil]
        load = _synthetic_series(rng, load_base, 0.02, 4.0, OBSERVATION_DAYS, floor=0.0)
        load = [(t, min(v, 130.0)) for t, v in load]
        rating = tx["_rating_mva"]
        load_mva = [(t, round(rating * v / 100.0, 3)) for t, v in load]
        _write_parquet(duck, obs_dir, entity_id, "oil_temperature", oil)
        _write_parquet(duck, obs_dir, entity_id, "winding_temperature", winding)
        _write_parquet(duck, obs_dir, entity_id, "load_factor", load)
        _write_parquet(duck, obs_dir, entity_id, "load_mva", load_mva)


def _feeder_intraday(
    rng: random.Random, regime: str, thermal_rating_a: float
) -> tuple[list, list, list]:
    """Hourly load_current (A), max_voltage (V) and export_flow (kW) over
    FEEDER_INTRADAY_DAYS. Two diurnal drivers pull in opposite directions:
    demand peaks in the evening (~18:00, drives load_current up), rooftop PV
    peaks at midday (~13:00, pushes voltage up and drives export). The regime
    sets the amplitudes so the LATEST snapshot lands where the derived ratio
    should read it."""
    import math

    now = datetime.now(UTC).replace(microsecond=0, minute=0, second=0)
    start = now - timedelta(days=FEEDER_INTRADAY_DAYS)
    hours = FEEDER_INTRADAY_DAYS * 24

    if regime == "thermal":
        demand_amp, pv_amp, base_load = 0.55, 0.15, 0.45
    elif regime == "voltage":
        demand_amp, pv_amp, base_load = 0.30, 0.55, 0.30
    else:  # normal
        demand_amp, pv_amp, base_load = 0.35, 0.25, 0.35

    load_current, max_voltage, export_flow = [], [], []
    for h in range(hours):
        t = start + timedelta(hours=h)
        hod = t.hour
        # demand bell around 18:00, pv bell around 13:00
        demand = math.exp(-((hod - 18) ** 2) / 12.0)
        pv = math.exp(-((hod - 13) ** 2) / 8.0)
        net = base_load + demand_amp * demand - 0.35 * pv_amp * pv
        net = max(0.05, net + rng.uniform(-0.03, 0.03))
        amps = round(thermal_rating_a * net, 2)
        # Voltage rises with PV export, sags a little under heavy demand.
        volts = (
            NOMINAL_VOLTAGE_V
            + (UPPER_VOLTAGE_V - NOMINAL_VOLTAGE_V) * (pv_amp * pv)
            - 6.0 * demand_amp * demand
            + rng.uniform(-1.2, 1.2)
        )
        export = round(max(0.0, pv_amp * pv * thermal_rating_a * 0.23 - demand * 40.0), 2)
        load_current.append((t, amps))
        max_voltage.append((t, round(volts, 2)))
        export_flow.append((t, export))

    # Pin the LATEST reading to the regime so the derived ratios (which read
    # `latest`) land in the intended constraint regardless of the wall-clock
    # hour the seed happens to run at. The diurnal history above still gives
    # the charts their PV-midday / demand-evening shape; this just makes the
    # current snapshot tell the truth about which limit binds. A slice of each
    # regime is pushed past the limit (utilisation >= 1.0 / headroom <= 0) so
    # "constrained" is visibly real, not just elevated.
    snap = now + timedelta(hours=1)
    if regime == "thermal":
        amps = thermal_rating_a * rng.uniform(0.9, 1.08)  # ~10% over the top end
        volts = NOMINAL_VOLTAGE_V + rng.uniform(2, 8)
        export = 0.0
    elif regime == "voltage":
        amps = thermal_rating_a * rng.uniform(0.28, 0.5)
        volts = rng.uniform(250.0, 256.5)  # at/over the 253 V ceiling
        export = thermal_rating_a * rng.uniform(0.15, 0.35)
    else:  # normal
        amps = thermal_rating_a * rng.uniform(0.45, 0.7)
        volts = NOMINAL_VOLTAGE_V + rng.uniform(4, 12)
        export = thermal_rating_a * rng.uniform(0.02, 0.08)
    load_current.append((snap, round(amps, 2)))
    max_voltage.append((snap, round(volts, 2)))
    export_flow.append((snap, round(export, 2)))
    return load_current, max_voltage, export_flow


def _generate_feeder_observations(
    duck: duckdb.DuckDBPyConnection, obs_dir: Path, feeders: list[dict], step: Phase
) -> None:
    rng = random.Random(22)
    # Isolated feeders carry no live telemetry, and drew no random numbers.
    live = [fd for fd in feeders if fd["operational_status"] != "isolated"]
    for done, fd in enumerate(live, start=1):
        step.count(done, len(live), "feeders")
        entity_id = f"feeder:{fd['id']}"
        cur, volt, exp = _feeder_intraday(rng, fd["_regime"], fd["_thermal_rating_a"])
        _write_parquet(duck, obs_dir, entity_id, "load_current", cur)
        _write_parquet(duck, obs_dir, entity_id, "max_voltage", volt)
        _write_parquet(duck, obs_dir, entity_id, "export_flow", exp)


def _generate_dt_observations(
    duck: duckdb.DuckDBPyConnection, obs_dir: Path, dtx: list[dict], step: Phase
) -> None:
    rng = random.Random(23)
    # Units out for maintenance carry no telemetry, and drew no random numbers.
    live = [dt for dt in dtx if dt["operational_status"] != "maintenance"]
    for done, dt in enumerate(live, start=1):
        step.count(done, len(live), "distribution transformers")
        entity_id = f"distribution_transformer:{dt['id']}"
        rating = dt["_rating_kva"]
        # Overloaded units run a base above nameplate; PV-heavy units draw
        # less net load (self-consumption) but the LATEST reading still lands
        # near/over rating for the "local constraint" story.
        base = rating * (
            rng.uniform(0.95, 1.15)
            if dt["operational_status"] == "overloaded"
            else rng.uniform(0.4, 0.8)
        )
        load = _synthetic_series(rng, base, 0.05, rating * 0.05, OBSERVATION_DAYS, floor=0.0)
        _write_parquet(duck, obs_dir, entity_id, "load_kva", [(t, round(v, 2)) for t, v in load])


# Columns starting with '_' are seeder scratch, not asset-register columns.
def _strip_private(rows: list[dict]) -> list[dict]:
    return [{k: v for k, v in row.items() if not k.startswith("_")} for row in rows]


def _write_empty_work_order_store(duck: duckdb.DuckDBPyConnection) -> None:
    """Write an empty components/work_orders.parquet with the schema the
    work_order_dispatch component writes. Lets the WorkOrder EntityType's
    `cmms` binding resolve at compile time before any work order
    has been raised; the first raise_work_order accumulates real rows into it
    atomically."""
    path = HERE / "components" / "work_orders.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    duck.execute(
        "COPY (SELECT "
        "  ''::VARCHAR AS id, ''::VARCHAR AS work_order, "
        "  ''::VARCHAR AS raised_at, ''::VARCHAR AS description, "
        "  ''::VARCHAR AS status, ''::VARCHAR AS priority, "
        "  ''::VARCHAR AS asset_id, ''::VARCHAR AS asset_type, "
        "  ''::VARCHAR AS defect_id, ''::VARCHAR AS defect_type, "
        "  ''::VARCHAR AS subject_id, ''::VARCHAR AS subject_type "
        "  WHERE false) "
        f"TO '{path.as_posix()}' (FORMAT PARQUET)"
    )


def _compile() -> None:
    """Compile the ontology, then build the graph index the actions traverse."""
    from henosis.cli.cmd_compile import compile_command

    # own_output: compile_command prints its own summary.
    with phase("compiling the ontology", indent="    ", own_output=True):
        compile_command(project=HERE)
    _sync()


def _sync() -> None:
    """Build the graph index. Inbound traversal reads graph_edges, not source."""
    from henosis.cli.cmd_sync import sync_command

    with phase("building the graph index", indent="    ", own_output=True):
        sync_command(project=HERE, max_rows=None)


def _populate() -> None:
    """Raise a work order for every open defect.

    The store seeded above is empty by design — work orders exist only because
    the action produced them. Running it here means a fresh `henosis init` has
    something in the WorkOrder type rather than an empty widget.
    """
    import sys
    from datetime import date

    from henosis.components import register_component
    from henosis.engine.engine import HenosisEngine

    sys.path.insert(0, str(HERE))
    from components.work_order_dispatch import WorkOrderDispatch

    register_component("work_order_dispatch", WorkOrderDispatch)
    raised_at = f"{date.today().isoformat()}T08:00:00+00:00"

    with (
        phase("running the demo's actions", indent="    ") as step,
        HenosisEngine(HERE, read_only=True) as engine,
    ):
        # No cap: the store should reflect every open defect, not an arbitrary
        # slice of them.
        defects = engine.select("entity.type == 'Defect'", order_by="occurred_at", limit=10_000)
        for done, defect in enumerate(defects.items, start=1):
            step.count(done, len(defects.items), "work orders")
            engine.perform_action("raise_work_order", defect.id, {"raised_at": raised_at})

    # Seeding actions are setup, not activity: start the demo with an empty action log.
    (HERE / ".henosis" / "action_log.jsonl").unlink(missing_ok=True)
    print(f"populated: {len(defects.items)} work order(s)", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the energy distributor demo project.")
    parser.add_argument(
        "--no-actions",
        action="store_true",
        help="seed and compile only, leaving the work-order store empty",
    )
    args = parser.parse_args()

    with phase("building the synthetic network", indent="    "):
        network = build_network()

    shutil.rmtree(DATA_DIR, ignore_errors=True)
    (DATA_DIR / "observations").mkdir(parents=True)

    with phase("asset register (SQLite)", indent="    ") as step:
        con = sqlite3.connect(DATA_DIR / "assets.db")
        try:
            for done, (table, rows) in enumerate(network.items(), start=1):
                step.count(done, len(network), table)
                _create_and_insert(con, table, _strip_private(rows))
            con.commit()
        finally:
            con.close()

    with phase("3D models (glTF)", indent="    "):
        import glb_gen

        glb_gen.generate(DATA_DIR / "documents" / "models")

    with phase("defect photos", indent="    "):
        _copy_defect_photos(network["defects"], DATA_DIR / "documents" / "photos")

    with phase("telemetry history (Parquet)", indent="    ") as step:
        duck = duckdb.connect()
        try:
            _generate_transformer_observations(
                duck, DATA_DIR / "observations", network["transformers"], step
            )
            _generate_feeder_observations(duck, DATA_DIR / "observations", network["feeders"], step)
            _generate_dt_observations(
                duck, DATA_DIR / "observations", network["distribution_transformers"], step
            )
            step.detail("work-order store")
            _write_empty_work_order_store(duck)
        finally:
            duck.close()

    counts = {k: len(v) for k, v in network.items()}
    print(f"seeded {DATA_DIR / 'assets.db'}: {counts}", flush=True)
    print(f"seeded telemetry under {DATA_DIR / 'observations'}", flush=True)
    print("bootstrapped empty components/work_orders.parquet", flush=True)

    _compile()
    if not args.no_actions:
        _populate()
        # Re-index: the entities the actions just produced are not in the graph
        # yet, and running this script standalone has no other sync after it.
        _sync()


if __name__ == "__main__":
    main()
