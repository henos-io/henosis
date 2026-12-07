#!/usr/bin/env python
"""Generates data/entities.db (SQLite) and data/observations/*.parquet from
legacy_fixtures.yaml — the Cooper Basin demo's stand-in "existing systems"
(an asset registry and a SCADA historian) that henosis.yaml's `asset_register`
and `scada_historian` connections point at.

Re-run freely: `data/` is rebuilt from scratch every time (gitignored,
never durable — regenerate locally with `python seed_demo.py`).

Only sqlite3 + duckdb (already a henosis dependency, used here purely to
write Parquet — no pandas/pyarrow needed) are used, kept deliberately
simple and single-use rather than a general schema-inference library.
"""

from __future__ import annotations

import argparse
import random
import shutil
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb
import yaml

from henosis.cli.progress import Phase, phase

HERE = Path(__file__).parent
DATA_DIR = HERE / "data"

# Wells/pipelines whose observation properties get synthetic time series.
# Non-producing/injecting wells deliberately get none — a useful case for
# derived_from's `default:` fallback once Phase 5 evaluates it.
WELL_OBSERVATION_PROPERTIES = [
    "gas_rate",
    "oil_rate",
    "water_rate",
    "tubing_head_pressure",
    "water_cut",
    "gas_oil_ratio",
]
PIPELINE_OBSERVATION_PROPERTIES = ["flow_rate", "inlet_pressure"]
COMPRESSOR_OBSERVATION_PROPERTIES = ["discharge_pressure", "throughput"]
OBSERVATION_DAYS = 120

# Deferment scenario (DEMO_SPEC.md §5.1): one constrained trunkline and one
# constrained flowline, with their upstream producers choked below their
# well-test deliverability so the deferment_attribution component has real gas
# to attribute. Keyed to the legacy_fixtures topology: pipeline 11 =
# Gidgealpa→Moomba Trunkline (defers wells 749, 753 through the gidg-sat
# compressor — a trunkline bottleneck curtailing several wells); pipeline 4 =
# Moomba 12 Flowline (defers the single well 1327 — a hot-flowline contrast).
CONSTRAINED_PIPELINE_IDS = {11, 4}
# well 1327 was remapped to entity id well:moomba-12 (FR-018 / T013) — it is the
# same choked producer behind the (now compressor-routed) Moomba 12 Flowline.
CHOKED_WELL_IDS = {749, 753, "moomba-12"}
_CONSTRAINED_INLET_FACTOR = 1.06  # inlet ~6% over mawp -> constraint_ratio ~1.05
_SLACK_INLET_FACTOR = 0.85  # comfortably below mawp -> ratio ~0.85
_NORMAL_GAS_BASE = 450_000.0
_CHOKED_GAS_BASE = 340_000.0  # throttled ~24% below an unconstrained peer

# Source status codes that mean the well is flowing (and so gets synthetic
# production series + a well test). CONSTR = producing-but-curtailed (FR-018).
_PRODUCING_STATUS_CODES = ("PRODN", "INJ", "CONSTR")

# well:moomba-12 — the "morning signal" worst well. Its gas_rate holds near a
# choked base then declines ~38% over its final ~10 days: by far the steepest
# slope in the field (every other producer drifts <2% across the whole window).
# FR-018 / T014 / SC-009.
_MOOMBA12_ID = "moomba-12"
_MOOMBA12_GAS_BASE = 340_000.0
_MOOMBA12_DECLINE_FRAC = 0.38
_MOOMBA12_DECLINE_DAYS = 10


def _sql_type(value: object) -> str:
    if isinstance(value, bool):
        return "INTEGER"
    if isinstance(value, int):
        return "INTEGER"
    if isinstance(value, float):
        return "REAL"
    return "TEXT"


def _add_well_poses(wells: list[dict]) -> None:
    """Fill each well's `pose_json` — its placement in its field's local frame,
    the pose `Field.contains` declares (models/field.yaml). A simple row per
    field, 8 m apart, mirroring the energy distributor's substation bays.
    Without it the binding's pose_column names a column the registry lacks and
    every Field relationship read fails.
    """
    by_field: dict[object, list[dict]] = {}
    for well in wells:
        by_field.setdefault(well.get("field_id"), []).append(well)
    for siblings in by_field.values():
        for i, well in enumerate(siblings):
            offset = round((i - (len(siblings) - 1) / 2) * 8.0, 2)
            well["pose_json"] = f'{{"position": [{offset}, 0, 0], "rotation": [0, 0, 0]}}'


def _copy_defect_photos(defects: list[dict], photos_dir: Path) -> None:
    """One inspection photo per defect, by defect type, from assets/photos/
    (Wikimedia Commons stand-ins; see assets/photos/ATTRIBUTION.md). Named like
    the `photo` document's path_template: photos/defect_<id>.jpg."""
    photos_dir.mkdir(parents=True, exist_ok=True)
    for defect in defects:
        photo = HERE / "assets" / "photos" / f"{defect['defect_type']}.jpg"
        if photo.is_file():
            shutil.copyfile(photo, photos_dir / f"defect_{defect['id']}.jpg")


def _create_and_insert(con: sqlite3.Connection, table_name: str, rows: list[dict]) -> None:
    if not rows:
        return
    # Union of keys across rows (order-preserving), so an optional column
    # present on only some rows — e.g. a network FK like feeds_pipeline_id —
    # still creates a column, null-filled where absent.
    columns = list(dict.fromkeys(k for row in rows for k in row))

    def _col_type(col: str) -> str:
        for row in rows:
            if row.get(col) is not None:
                return _sql_type(row[col])
        return "TEXT"

    col_defs = ", ".join(f"{col} {_col_type(col)}" for col in columns)
    con.execute(f"CREATE TABLE {table_name} ({col_defs})")
    placeholders = ", ".join("?" for _ in columns)
    con.executemany(
        f"INSERT INTO {table_name} ({', '.join(columns)}) VALUES ({placeholders})",
        [tuple(row.get(col) for col in columns) for row in rows],
    )


def _escape_entity_id_for_path(entity_id: str) -> str:
    """`{entity_id}` in a path_template resolves to e.g. 'well:12', but a
    literal ':' is illegal in an NTFS path component. Substitute ':' -> '_'
    on the write side here; Phase 3's engine-side path-template resolver
    must apply the identical rule on the read side (see
    CONNECTOR_INTERFACE.md's path-template resolution note).
    """
    return entity_id.replace(":", "_")


def _synthetic_series(
    rng: random.Random, base: float, trend_per_day: float, noise: float, days: int
) -> list[tuple[datetime, float]]:
    now = datetime.now(UTC).replace(microsecond=0)
    start = now - timedelta(days=days)
    points = []
    value = base
    for i in range(days):
        t = start + timedelta(days=i)
        value = max(0.0, value + trend_per_day + rng.uniform(-noise, noise))
        points.append((t, round(value, 3)))
    return points


def _moomba12_gas_series(rng: random.Random, days: int) -> list[tuple[datetime, float]]:
    """well:moomba-12's gas_rate: near-flat at its choked base, then a sharp
    ~38% decline across the final ~10 days — the steepest slope in the field
    (FR-018 / T014). The last (most recent) point is the low, so the chart reads
    as a fresh, ongoing drop."""
    now = datetime.now(UTC).replace(microsecond=0)
    start = now - timedelta(days=days)
    decline_start = days - 1 - _MOOMBA12_DECLINE_DAYS
    base = _MOOMBA12_GAS_BASE
    points: list[tuple[datetime, float]] = []
    for i in range(days):
        t = start + timedelta(days=i)
        if i <= decline_start:
            value = base - i * 20.0 + rng.uniform(-4_000.0, 4_000.0)
        else:
            frac = min(1.0, (i - decline_start) / _MOOMBA12_DECLINE_DAYS)
            value = base * (1.0 - _MOOMBA12_DECLINE_FRAC * frac) + rng.uniform(-2_000.0, 2_000.0)
        points.append((t, round(max(0.0, value), 3)))
    return points


def _write_observation_parquet(
    duck: duckdb.DuckDBPyConnection,
    obs_dir: Path,
    entity_id: str,
    property_name: str,
    series: list[tuple[datetime, float]],
) -> None:
    entity_dir = obs_dir / _escape_entity_id_for_path(entity_id)
    entity_dir.mkdir(parents=True, exist_ok=True)
    path = entity_dir / f"{property_name}.parquet"

    duck.execute("CREATE TEMP TABLE obs (t TIMESTAMP, v DOUBLE)")
    try:
        duck.executemany("INSERT INTO obs VALUES (?, ?)", series)
        duck.execute(f"COPY obs TO '{path.as_posix()}' (FORMAT PARQUET)")
    finally:
        duck.execute("DROP TABLE obs")


def _generate_well_observations(
    duck: duckdb.DuckDBPyConnection, obs_dir: Path, wells: list[dict], step: Phase
) -> None:
    rng = random.Random(42)
    # Filtered up front rather than skipped in the loop, so the progress count
    # has a total. Non-producing wells drew no random numbers either way, so
    # the generated series are unchanged.
    producing = [w for w in wells if w.get("status_code") in _PRODUCING_STATUS_CODES]
    for done, well in enumerate(producing, start=1):
        step.count(done, len(producing), "wells")
        entity_id = f"well:{well['id']}"
        # A choked well (upstream of a constrained segment) produces below its
        # deliverability — a lower gas_rate base — so potential minus actual is
        # positive deferment. Every other producer flows near its potential.
        gas_base = _CHOKED_GAS_BASE if well["id"] in CHOKED_WELL_IDS else _NORMAL_GAS_BASE
        series_specs = {
            "gas_rate": (gas_base, -50.0, 8_000.0),
            "oil_rate": (120.0, -0.2, 10.0),
            "water_rate": (30.0, 0.3, 5.0),
            "tubing_head_pressure": (9500.0, -3.0, 150.0),
            "water_cut": (15.0, 0.05, 1.5),
            "gas_oil_ratio": (2500.0, 0.5, 40.0),
        }
        for prop in WELL_OBSERVATION_PROPERTIES:
            base, trend, noise = series_specs[prop]
            if prop == "gas_rate" and well["id"] == _MOOMBA12_ID:
                series = _moomba12_gas_series(rng, OBSERVATION_DAYS)
            else:
                series = _synthetic_series(rng, base, trend, noise, OBSERVATION_DAYS)
            if prop == "water_cut":
                series = [(t, min(v, 100.0)) for t, v in series]
            _write_observation_parquet(duck, obs_dir, entity_id, prop, series)


def _generate_pipeline_observations(
    duck: duckdb.DuckDBPyConnection, obs_dir: Path, pipelines: list[dict], step: Phase
) -> None:
    rng = random.Random(43)
    for done, pipeline in enumerate(pipelines, start=1):
        step.count(done, len(pipelines), "pipelines")
        entity_id = f"pipeline:{pipeline['id']}"
        # inlet_pressure relative to mawp encodes the constraint story: a
        # constrained segment runs near/over its mawp (constraint_ratio >= ~1),
        # every other modeled segment sits comfortably below it. A segment with
        # no mawp is an unmodeled gathering line — keep a nominal base.
        mawp = pipeline.get("mawp_kpa")
        if mawp:
            factor = (
                _CONSTRAINED_INLET_FACTOR
                if pipeline["id"] in CONSTRAINED_PIPELINE_IDS
                else _SLACK_INLET_FACTOR
            )
            inlet_base = mawp * factor
        else:
            inlet_base = 8500.0
        series_specs = {
            "flow_rate": (300_000.0, -20.0, 5_000.0),
            "inlet_pressure": (inlet_base, -1.0, 100.0),
        }
        for prop in PIPELINE_OBSERVATION_PROPERTIES:
            base, trend, noise = series_specs[prop]
            series = _synthetic_series(rng, base, trend, noise, OBSERVATION_DAYS)
            _write_observation_parquet(duck, obs_dir, entity_id, prop, series)


def _generate_compressor_observations(
    duck: duckdb.DuckDBPyConnection, obs_dir: Path, compressors: list[dict], step: Phase
) -> None:
    rng = random.Random(44)
    series_specs = {
        "discharge_pressure": (10_200.0, -1.0, 120.0),
        "throughput": (250_000.0, -30.0, 6_000.0),
    }
    for done, compressor in enumerate(compressors, start=1):
        step.count(done, len(compressors), "compressors")
        entity_id = f"compressor:{compressor['id']}"
        for prop in COMPRESSOR_OBSERVATION_PROPERTIES:
            base, trend, noise = series_specs[prop]
            series = _synthetic_series(rng, base, trend, noise, OBSERVATION_DAYS)
            _write_observation_parquet(duck, obs_dir, entity_id, prop, series)


# Last-recorded well-test deliverability, a stand-in for a separate well-test
# system. Two consumers:
#   * Field.run_production_allocation (models/field.yaml § actions) splits the
#     field's metered gas pro-rata to these rates;
#   * the deferment_attribution component (DEMO_SPEC.md §5.1) reads each well's
#     test rate as its UNCONSTRAINED potential — deferment = potential - actual.
# Every networked producer gets a test (keyed to the fixtures' well ids). A
# choked well's potential sits well above its throttled actual gas_rate, so real
# gas is deferred; an unconstrained well's potential tracks its actual, so it
# defers ~nothing.
def _build_well_tests(fixtures: dict) -> list[dict]:
    test_date = (datetime.now(UTC) - timedelta(days=3)).replace(microsecond=0).isoformat()
    tests: list[dict] = []
    for well in fixtures["wells"]:
        if well.get("feeds_pipeline_id") is None or (
            well.get("status_code") not in _PRODUCING_STATUS_CODES
        ):
            continue
        choked = well["id"] in CHOKED_WELL_IDS
        gas_base = _CHOKED_GAS_BASE if choked else _NORMAL_GAS_BASE
        # Potential = the deliverability the last well test measured. A choked
        # well could flow well above its throttled rate; an open well is near it.
        potential = gas_base * (1.42 if choked else 1.02)
        tests.append(
            {
                "well_id": well["id"],
                "field_id": well["field_id"],
                "test_date": test_date,
                "test_gas_rate_m3d": round(potential, 1),
            }
        )
    return tests


# Loss accounting: (cause, events per well over the window, hours range, share of rate lost).
_DEFERMENT_CAUSES = [
    ("compressor_trip", 0.8, (2, 14), 1.0),
    ("planned_maintenance", 0.35, (12, 60), 1.0),
    ("liquid_loading", 0.5, (24, 120), 0.35),
    ("hydrate", 0.25, (4, 20), 0.8),
    ("equipment_failure", 0.3, (8, 72), 1.0),
]


def _build_deferments(fixtures: dict) -> list[dict]:
    """Deferment events over the observation window. The choked wells carry a
    recurring downstream_constraint loss; Moomba 12's recent decline is booked
    as unexplained, so the loss screen points at the same story as its trend."""
    rng = random.Random(77)
    end = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    start = end - timedelta(days=OBSERVATION_DAYS)
    producing = [w for w in fixtures["wells"] if w.get("status_code") in _PRODUCING_STATUS_CODES]
    events: list[tuple[object, str, datetime, float, float]] = []
    for well in producing:
        choked = well["id"] in CHOKED_WELL_IDS
        rate = _CHOKED_GAS_BASE * 1.42 if choked else _NORMAL_GAS_BASE * 1.02
        for cause, per_well, (h_lo, h_hi), share in _DEFERMENT_CAUSES:
            n = int(per_well) + (1 if rng.random() < per_well % 1 else 0)
            for _ in range(n):
                hours = rng.uniform(h_lo, h_hi)
                at = start + timedelta(hours=rng.uniform(0, OBSERVATION_DAYS * 24 - hours))
                events.append((well["id"], cause, at, hours, rate * share * rng.uniform(0.7, 1.0)))
        if choked:
            # The constraint binds most weeks: back-to-back multi-day curtailments.
            at = start
            while at < end - timedelta(days=2):
                hours = rng.uniform(48, 144)
                events.append(
                    (
                        well["id"],
                        "downstream_constraint",
                        at,
                        hours,
                        rate - _CHOKED_GAS_BASE + rng.uniform(-8_000, 8_000),
                    )
                )
                at += timedelta(hours=hours + rng.uniform(12, 72))
    decline_start = end - timedelta(days=_MOOMBA12_DECLINE_DAYS)
    events.append(
        (
            _MOOMBA12_ID,
            "unexplained",
            decline_start,
            _MOOMBA12_DECLINE_DAYS * 24.0,
            _MOOMBA12_GAS_BASE * _MOOMBA12_DECLINE_FRAC / 2,
        )
    )

    rows: list[dict] = []
    for n, (well_id, cause, at, hours, rate_lost) in enumerate(
        sorted(events, key=lambda e: e[2]), start=1
    ):
        finish = min(at + timedelta(hours=hours), end)
        hours = (finish - at).total_seconds() / 3600
        rows.append(
            {
                "id": n,
                "deferment_no": f"DEF-{n:05d}",
                "well_id": str(well_id),
                "cause": cause,
                "started_at": at.replace(microsecond=0).isoformat(),
                "ended_at": None if finish >= end else finish.replace(microsecond=0).isoformat(),
                "duration_h": round(hours, 1),
                "rate_lost_m3d": round(rate_lost, 1),
                "deferred_volume_m3": round(rate_lost * hours / 24, 1),
            }
        )
    return rows


def _write_empty_deferment_store(duck: duckdb.DuckDBPyConnection) -> None:
    """Write an empty components/deferment.parquet with the schema the
    deferment_attribution component writes (DEMO_SPEC.md §5.1). This lets
    Well.deferred_gas's `deferment_model` binding resolve at compile time,
    before the component has ever run; the first run overwrites this file
    atomically with real rows."""
    path = HERE / "components" / "deferment.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    duck.execute(
        "COPY (SELECT "
        "  ''::VARCHAR AS production_date, NULL::BIGINT AS well_id, "
        "  ''::VARCHAR AS well, ''::VARCHAR AS constraining_segment, "
        "  ''::VARCHAR AS segment_name, NULL::DOUBLE AS constraint_ratio, "
        "  NULL::DOUBLE AS potential_gas_m3d, NULL::DOUBLE AS actual_gas_m3d, "
        "  NULL::DOUBLE AS deferred_gas_m3d "
        "  WHERE false) "
        f"TO '{path.as_posix()}' (FORMAT PARQUET)"
    )


def _write_empty_work_order_store(duck: duckdb.DuckDBPyConnection) -> None:
    """Write an empty components/work_orders.parquet with the schema the
    work_order_dispatch component writes (DEMO_SPEC.md §5.5). Lets the
    WorkOrder EntityType's `cmms` binding resolve at compile time
    before any work order has been raised; the first Defect.raise_work_order
    accumulates real rows into it atomically."""
    path = HERE / "components" / "work_orders.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    duck.execute(
        "COPY (SELECT "
        "  ''::VARCHAR AS id, ''::VARCHAR AS work_order, ''::VARCHAR AS name, "
        "  ''::VARCHAR AS raised_at, ''::VARCHAR AS description, "
        "  ''::VARCHAR AS status, ''::VARCHAR AS priority, "
        "  ''::VARCHAR AS asset_id, ''::VARCHAR AS asset_type, "
        "  ''::VARCHAR AS defect_id, ''::VARCHAR AS defect_type, "
        # The action subject as a fully-qualified id (well:/pipeline:/
        # compressor:/defect:), backing the WorkOrder.subject relationship — a
        # uniform edge to whatever the order was raised on, so it shows in
        # graph/map. Columns are type-agnostic VARCHAR, so a compressor subject
        # needs no schema change (FR-018 / T016).
        "  ''::VARCHAR AS subject_id, ''::VARCHAR AS subject_type "
        "  WHERE false) "
        f"TO '{path.as_posix()}' (FORMAT PARQUET)"
    )


def _write_empty_recommendation_store(duck: duckdb.DuckDBPyConnection) -> None:
    """Write an empty components/recommendations.parquet with the schema the
    recommendation_log component writes, so the Recommendation type resolves
    before any recommendation has been saved."""
    path = HERE / "components" / "recommendations.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    duck.execute(
        "COPY (SELECT "
        + ", ".join(
            f"''::VARCHAR AS {c}"
            for c in (
                "id",
                "title",
                "summary",
                "priority",
                "status",
                "created_at",
                "author",
                "proposed_action",
                "subject_id",
                "subject_type",
            )
        )
        + f" WHERE false) TO '{path.as_posix()}' (FORMAT PARQUET)"
    )


def _write_empty_schedule_store(duck: duckdb.DuckDBPyConnection) -> None:
    """Write an empty components/schedule.parquet with the schema the
    maintenance_schedule component writes (SCHEDULING_DEMO_SPEC.md). Lets the
    Activity EntityType's `maintenance_planner` binding resolve at compile time before
    any schedule has been built; the first Basin.schedule_maintenance run
    overwrites this file atomically with the planned activities."""
    path = HERE / "components" / "schedule.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    duck.execute(
        "COPY (SELECT "
        "  ''::VARCHAR AS id, ''::VARCHAR AS activity_id, ''::VARCHAR AS name, "
        "  ''::VARCHAR AS description, "
        "  ''::VARCHAR AS work_order_id, ''::VARCHAR AS planned_start, "
        "  ''::VARCHAR AS planned_finish, NULL::BIGINT AS duration_days, "
        "  ''::VARCHAR AS crew_name, "
        "  NULL::BIGINT AS total_float_days, NULL::BOOLEAN AS is_critical, "
        "  ''::VARCHAR AS priority, ''::VARCHAR AS crew_id, ''::VARCHAR AS crew_name, "
        "  ''::VARCHAR AS asset_id, ''::VARCHAR AS asset_type, "
        "  NULL::DOUBLE AS production_recovery_m3d, ''::VARCHAR AS predecessor_id, "
        "  NULL::BIGINT AS predecessor_count, ''::VARCHAR AS status "
        "  WHERE false) "
        f"TO '{path.as_posix()}' (FORMAT PARQUET)"
    )


def _create_allocation_tables(con: sqlite3.Connection, fixtures: dict) -> None:
    """well_tests + field_meter (seeded inputs) and allocated_production (empty
    — the destination Field.run_production_allocation writes into). Created
    explicitly so the empty results table has a deterministic schema the action
    can INSERT into and Well.allocated_gas can read back."""
    _create_and_insert(con, "well_tests", _build_well_tests(fixtures))
    # Field inlet-meter readings, backing Field.metered_gas — the allocation
    # action reads its measured_gas_m3 input from here. Timestamped ~now so it
    # falls inside the action input's trailing window.
    reading_t = (datetime.now(UTC) - timedelta(hours=1)).replace(microsecond=0).isoformat()
    _create_and_insert(
        con,
        "field_meter",
        [
            {"field_id": 1, "t": reading_t, "v": 505_000.0},  # Moomba
            {"field_id": 2, "t": reading_t, "v": 348_000.0},  # Big Lake
        ],
    )
    con.execute(
        "CREATE TABLE allocated_production ("
        "  field_id INTEGER,"
        # well_id is TEXT: most raw well ids are numeric, but well:moomba-12
        # carries a string raw id (FR-018), so the FK column must be text.
        "  well_id TEXT,"
        "  production_date TEXT,"
        "  measured_gas_m3 REAL,"
        "  allocation_factor REAL,"
        "  allocated_gas_m3 REAL"
        ")"
    )


def _compile() -> None:
    """Compile the ontology, then build the graph index.

    The sync is not optional here: deferment attribution traverses `feeds`
    inbound, and inbound traversal reads graph_edges rather than the source.
    """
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


def _example_recommendation(engine) -> None:
    """One recommendation about the basin's biggest deferment, written from the data as an agent
    would, so the Recommendations page has something to review."""
    import html

    worst, worst_loss = None, 0.0
    for w in engine.list_entities("Well", limit=5000).items:
        try:
            value = engine.get_latest_observation(w.id, "deferred_gas").value
        except Exception:  # noqa: BLE001 — a well with no deferment
            continue
        if isinstance(value, (int, float)) and value > worst_loss:
            worst, worst_loss = w, float(value)
    if worst is None:
        return
    name = worst.identity.get("name") or worst.id
    findings = [
        r.target
        for r in engine.get_relationships(worst.id, "defects").items
        if r.target.state.get("severity") in {"critical", "warning"}
    ]
    items = "".join(
        f"<li><b>{html.escape(str(d.identity.get('name') or d.id))}</b> "
        f"({html.escape(str(d.state.get('severity')))})</li>"
        for d in findings
    )
    report = (
        '<article style="font-family:system-ui,sans-serif;line-height:1.5;max-width:46rem">'
        '<h2 style="font-size:1.1rem;margin:0 0 .5rem">'
        f"Recover the deferred gas at {html.escape(name)}</h2>"
        f"<p>{html.escape(name)} is the largest single source of deferred gas in the basin, at "
        f"<b>{worst_loss:,.0f} m&sup3;/d</b>. It is curtailed by a constraint downstream, so the "
        "network has to be relieved for the well to recover.</p>"
        + (
            f"<p>It also has open findings that need a shut-in to fix:</p><ul>{items}</ul>"
            if items
            else ""
        )
        + "<h3 style='font-size:1rem;margin:1rem 0 .25rem'>Recommendation</h3>"
        "<p>Raise a work order for the open findings and schedule it inside the window when the "
        "downstream constraint is relieved, so the well is shut in once, not twice.</p></article>"
    )
    engine.perform_action(
        "save_recommendation",
        worst.id,
        {
            "title": f"Recover {name}'s deferred gas: relieve the constraint and fix its "
            "findings in one shut-in",
            "summary": f"{name} is the basin's largest deferment ({worst_loss:,.0f} m³/d). "
            "Clear the "
            "downstream constraint and repair its open findings in the same shut-in.",
            "priority": "urgent" if findings else "elevated",
            "proposed_action": "raise_work_order",
            "report_html": report,
            "author": "henosis agent",
        },
    )


def _populate() -> None:
    """Run the actions that fill the component-owned stores.

    The stores seeded above are empty by design — work orders, deferment and the
    maintenance schedule exist only because an action produced them. Running them
    here means a fresh `henosis init` has something in every widget.
    """
    import sys
    from datetime import date, timedelta

    from henosis.components import register_component
    from henosis.engine.engine import HenosisEngine

    sys.path.insert(0, str(HERE))
    from components.deferment_attribution import DefermentAttribution
    from components.maintenance_schedule import MaintenanceSchedule
    from components.recommendation_store import RecommendationStore
    from components.schedule_dispatch import ScheduleDispatch
    from components.work_order_dispatch import WorkOrderDispatch

    register_component("deferment_attribution", DefermentAttribution)
    register_component("work_order_dispatch", WorkOrderDispatch)
    register_component("maintenance_schedule", MaintenanceSchedule)
    register_component("schedule_dispatch", ScheduleDispatch)
    register_component("recommendation_log", RecommendationStore)

    today = date.today()
    # Next Monday, so the plan lands inside the Canvas schedule's default window.
    schedule_start = (today + timedelta(days=(7 - today.weekday()) % 7 or 7)).isoformat()
    raised_at = f"{today.isoformat()}T08:00:00+00:00"

    with (
        phase("running the demo's actions", indent="    ") as step,
        HenosisEngine(HERE, read_only=True) as engine,
    ):
        basin = engine.list_entities("Basin", limit=1).items[0]

        step.detail("deferment attribution")
        engine.perform_action(
            "run_deferment_attribution", basin.id, {"production_date": today.isoformat()}
        )

        # No cap: the store should reflect every open defect, not an arbitrary
        # slice of them.
        defects = engine.select("entity.type == 'Defect'", order_by="occurred_at", limit=10_000)
        for done, defect in enumerate(defects.items, start=1):
            step.count(done, len(defects.items), "work orders")
            engine.perform_action("raise_work_order", defect.id, {"raised_at": raised_at})

        step.detail("maintenance schedule")
        schedule = engine.perform_action(
            "schedule_maintenance", basin.id, {"schedule_start": schedule_start}
        )

        step.detail("example recommendation")
        _example_recommendation(engine)

    # Seeding actions are setup, not activity: start the demo with an empty action log.
    (HERE / ".henosis" / "action_log.jsonl").unlink(missing_ok=True)
    print(
        f"populated: {len(defects.items)} work order(s), "
        f"{schedule.rows_affected} scheduled activity(s)",
        flush=True,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the Cooper Basin demo project.")
    parser.add_argument(
        "--no-actions",
        action="store_true",
        help="seed and compile only, leaving the component stores empty",
    )
    args = parser.parse_args()

    fixtures = yaml.safe_load((HERE / "legacy_fixtures.yaml").read_text(encoding="utf-8"))

    shutil.rmtree(DATA_DIR, ignore_errors=True)
    (DATA_DIR / "observations").mkdir(parents=True)

    _add_well_poses(fixtures["wells"])

    with phase("asset registry (SQLite)", indent="    ") as step:
        sqlite_con = sqlite3.connect(DATA_DIR / "entities.db")
        try:
            for done, (table_name, rows) in enumerate(fixtures.items(), start=1):
                step.count(done, len(fixtures), table_name)
                _create_and_insert(sqlite_con, table_name, rows)
            _create_and_insert(sqlite_con, "deferments", _build_deferments(fixtures))
            _create_allocation_tables(sqlite_con, fixtures)
            sqlite_con.commit()
        finally:
            sqlite_con.close()

    with phase("3D models (glTF)", indent="    "):
        import glb_gen

        glb_gen.generate(DATA_DIR / "documents" / "models")

    with phase("defect photos", indent="    "):
        _copy_defect_photos(fixtures["defects"], DATA_DIR / "documents" / "photos")

    with phase("SCADA history (Parquet)", indent="    ") as step:
        duck_con = duckdb.connect()
        try:
            _generate_well_observations(
                duck_con, DATA_DIR / "observations", fixtures["wells"], step
            )
            _generate_pipeline_observations(
                duck_con, DATA_DIR / "observations", fixtures["pipelines"], step
            )
            _generate_compressor_observations(
                duck_con, DATA_DIR / "observations", fixtures["compressors"], step
            )
            step.detail("component stores")
            _write_empty_deferment_store(duck_con)
            _write_empty_work_order_store(duck_con)
            _write_empty_schedule_store(duck_con)
            _write_empty_recommendation_store(duck_con)
        finally:
            duck_con.close()

    print(f"seeded {DATA_DIR / 'entities.db'} and {DATA_DIR / 'observations'}", flush=True)

    _compile()
    if not args.no_actions:
        _populate()
        # Re-index: the entities the actions just produced are not in the graph
        # yet, and running this script standalone has no other sync after it.
        _sync()


if __name__ == "__main__":
    main()
