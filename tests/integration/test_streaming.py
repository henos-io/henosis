"""Streamed observations end to end: a replay feed, topic-bound observations, a
location read from the latest position, and the SSE endpoint."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import yaml
from fastapi.testclient import TestClient

from henosis.engine.engine import HenosisEngine
from henosis.ontology import store
from henosis.ontology.compiler import compile_project
from henosis.ontology.loader import extract_project_and_entity_types, load_all_documents
from henosis.ontology.validator import validate_documents
from henosis.serving.api.app import create_app
from henosis.streaming import hub_for

_PROJECT = {
    "type": "Project",
    "name": "fleet",
    "version": "0.1.0",
    "connections": {
        "db": {"type": "sqlite", "path": "data/fleet.db"},
        "feed": {"type": "replay", "path": "data/feed.parquet"},
    },
    "ontology": {"model_files": ["models/*.yaml"]},
}

_VEHICLE = {
    "type": "EntityType",
    "name": "Vehicle",
    "extends": "PhysicalAsset",
    "identity": {"name": {"type": "string", "required": True}},
    "spatial": {"geometry": "point", "from_observation": "position"},
    "observations": {
        "position": {
            "value_type": "geometry",
            "data_source": {
                "connection": "feed",
                "topic_template": "fleet/{raw_id}/{property}",
                "retain_hours": 2,
            },
        },
        "speed": {
            "value_type": "float",
            "unit": "kt",
            "data_source": {"connection": "feed", "topic_template": "fleet/{raw_id}/{property}"},
        },
        # Two observations carried by one message on one topic.
        "heading": {
            "value_type": "float",
            "data_source": {
                "connection": "feed",
                "topic_template": "nav/{raw_id}",
                "field": "heading",
            },
        },
        "altitude": {
            "value_type": "float",
            "data_source": {
                "connection": "feed",
                "topic_template": "nav/{raw_id}",
                "field": "altitude",
            },
        },
    },
    "data_source": {
        "connection": "db",
        "table": "vehicles",
        "id_column": "id",
        "id_prefix": "vehicle:",
        "columns": {"identity.name": "name"},
    },
}


def _point(lon: float, lat: float) -> str:
    return json.dumps({"type": "Point", "coordinates": [lon, lat]})


@pytest.fixture(scope="module")
def project(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("fleet")
    (root / "models").mkdir()
    (root / "data").mkdir()
    (root / "henosis.yaml").write_text(yaml.safe_dump(_PROJECT))
    (root / "models" / "vehicle.yaml").write_text(yaml.safe_dump(_VEHICLE))
    con = sqlite3.connect(root / "data" / "fleet.db")
    con.execute("CREATE TABLE vehicles (id TEXT, name TEXT)")
    con.executemany("INSERT INTO vehicles VALUES (?, ?)", [("a", "Alpha"), ("b", "Bravo")])
    con.commit()
    con.close()

    now = datetime.now(UTC).replace(tzinfo=None)
    rows = [
        ("fleet/a/position", now - timedelta(minutes=2), _point(138.5, -34.9)),
        ("fleet/a/position", now - timedelta(minutes=1), _point(138.6, -34.8)),
        ("fleet/a/speed", now - timedelta(minutes=1), "210"),
        ("fleet/b/position", now - timedelta(minutes=1), _point(150.0, -20.0)),
        ("fleet/b/position", now + timedelta(hours=1), _point(151.0, -21.0)),  # not due yet
        ("nav/a", now - timedelta(minutes=2), json.dumps({"heading": 90, "altitude": 1000})),
        ("nav/a", now - timedelta(minutes=1), json.dumps({"heading": 95})),  # no altitude
    ]
    topics, times, values = zip(*rows, strict=True)
    pq.write_table(
        pa.table({"topic": list(topics), "t": list(times), "value": list(values)}),
        root / "data" / "feed.parquet",
    )

    docs = load_all_documents(root)
    result = validate_documents(docs, project_dir=root)
    assert result.ok, [f"{i.path}: {i.message}" for i in result.errors]
    project_doc, entity_types = extract_project_and_entity_types(docs)
    compile_project(project_doc, entity_types, store.default_ontology_path(root))
    yield root
    hub_for(root).stop()


def test_latest_streamed_readings_are_typed(project: Path) -> None:
    with HenosisEngine(project) as engine:
        assert engine.get_latest_observation("vehicle:a", "speed").value == 210.0
        assert json.loads(engine.get_latest_observation("vehicle:b", "position").value)[
            "coordinates"
        ] == [150.0, -20.0]


def test_one_message_feeds_several_observations(project: Path) -> None:
    with HenosisEngine(project) as engine:
        assert engine.get_latest_observation("vehicle:a", "heading").value == 95.0
        # The newest message has no altitude, so the latest altitude is the one before it.
        assert engine.get_latest_observation("vehicle:a", "altitude").value == 1000.0
        assert engine.get_type("Vehicle").observations[0].streamed is True


def test_window_reads_the_buffer(project: Path) -> None:
    now = datetime.now(UTC)
    with HenosisEngine(project) as engine:
        result = engine.get_observations(
            "vehicle:a", "position", now - timedelta(minutes=10), now, aggregation="last"
        )
    assert len(result.points) == 2


def test_location_is_the_latest_position(project: Path) -> None:
    with HenosisEngine(project) as engine:
        one = engine.get_entity(
            "Vehicle", "vehicle:a", fields=["identity.name", "spatial.geometry"]
        )
        listed = engine.list_entities("Vehicle", fields=["*"])
        near = engine.select("entity.type == 'Vehicle' && within(entity, 138, -35.5, 139, -34)")
    assert json.loads(one.spatial["geometry"])["coordinates"] == [138.6, -34.8]
    assert {e.id: bool(e.spatial) for e in listed.items} == {"vehicle:a": True, "vehicle:b": True}
    assert [e.id for e in near.items] == ["vehicle:a"]


def test_type_reports_where_its_location_comes_from(project: Path) -> None:
    with HenosisEngine(project) as engine:
        assert engine.get_type("Vehicle").spatial["from_observation"] == "position"


def test_sse_snapshot_sends_the_latest_reading_of_each_topic(project: Path) -> None:
    with (
        TestClient(create_app(project)) as client,
        client.stream(
            "GET",
            "/v1/stream",
            params={
                "type": "Vehicle",
                "properties": "position,speed,heading,altitude",
                "snapshot": "true",
            },
        ) as resp,
    ):
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        events = [json.loads(line[6:]) for line in resp.iter_lines() if line.startswith("data: ")]
    got = {(e["id"], e["property"]) for e in events}
    assert got == {
        ("vehicle:a", "position"),
        ("vehicle:a", "speed"),
        ("vehicle:b", "position"),
        ("vehicle:a", "heading"),
        ("vehicle:a", "altitude"),
    }
    assert next(e for e in events if e["property"] == "altitude")["value"] == 1000.0
    assert next(e for e in events if e["property"] == "speed")["value"] == 210.0


def test_sse_rejects_a_type_without_streams(project: Path) -> None:
    with TestClient(create_app(project)) as client:
        assert (
            client.get("/v1/stream", params={"type": "Vehicle", "properties": "nope"}).status_code
            == 404
        )
