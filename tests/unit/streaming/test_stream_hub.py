"""The stream hub's buffer, topic templates, MQTT payload parsing and the replay source."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from henosis.engine.types import ConnectorError
from henosis.streaming.hub import Message, StreamHub, expand_topic, topic_pattern
from henosis.streaming.mqtt import parse_payload


def _hub(retain_hours: float = 1) -> StreamHub:
    hub = StreamHub()
    hub._retain["c"] = timedelta(hours=retain_hours)
    return hub


def test_latest_and_window_in_time_order() -> None:
    hub = _hub()
    now = datetime.now(UTC)
    for minutes, v in ((-3, 1), (-1, 3), (-2, 2)):  # one arrives out of order
        hub.publish(Message("c", "t", now + timedelta(minutes=minutes), v))
    assert hub.latest("c", "t") == (now - timedelta(minutes=1), 3)
    rows = hub.window("c", "t", now - timedelta(minutes=10), now)
    assert [v for _, v in rows] == [1, 2, 3]


def test_readings_outside_the_retain_window_are_dropped() -> None:
    hub = _hub(retain_hours=1)
    hub.publish(Message("c", "t", datetime.now(UTC) - timedelta(hours=2), "old"))
    assert hub.latest("c", "t") is None


def test_latest_ignores_readings_not_yet_due() -> None:
    hub = _hub()
    now = datetime.now(UTC)
    hub.publish(Message("c", "t", now - timedelta(seconds=5), "now"))
    hub.publish(Message("c", "t", now + timedelta(hours=1), "later"))
    assert hub.latest("c", "t")[1] == "now"


def test_listeners_get_each_reading_until_unsubscribed() -> None:
    hub = _hub()
    got: list[Message] = []
    unsubscribe = hub.subscribe(got.append)
    hub.publish(Message("c", "t", datetime.now(UTC), 1))
    unsubscribe()
    hub.publish(Message("c", "t", datetime.now(UTC), 2))
    assert [m.value for m in got] == [1]


@pytest.mark.parametrize(
    ("template", "topic", "group", "value"),
    [
        ("fleet/{raw_id}/{property}", "fleet/VH-FVB/position", "raw_id", "VH-FVB"),
        ("ids/{entity_id}/pos", "ids/aircraft:VH-FVB/pos", "entity_id", "aircraft:VH-FVB"),
    ],
)
def test_topic_pattern_captures_the_id(template, topic, group, value) -> None:
    m = topic_pattern(template, "position").match(topic)
    assert m is not None and m.group(group) == value
    assert topic_pattern(template, "position").match(topic + "/extra") is None


def test_expand_topic_fills_every_placeholder() -> None:
    assert expand_topic("a/{raw_id}/{property}", "x:1", "1", "speed") == "a/1/speed"


def test_mqtt_json_payload_with_time_and_geojson_value() -> None:
    at, value = parse_payload(
        b'{"t": "2026-12-05T10:00:00Z", "value": {"type": "Point", "coordinates": [1, 2]}}', "json"
    )
    assert at == datetime(2026, 12, 5, 10, tzinfo=UTC)
    assert value == '{"type": "Point", "coordinates": [1, 2]}'


def test_mqtt_payload_with_several_observations() -> None:
    at, value = parse_payload(b'{"t": 1767225600, "track": 90, "ground_speed": 210}', "json")
    assert at == datetime.fromtimestamp(1767225600, UTC)
    assert value == {"track": 90, "ground_speed": 210}


def test_mqtt_raw_payload_is_text_at_receipt_time() -> None:
    before = datetime.now(UTC)
    at, value = parse_payload(b"212.5", "raw")
    assert value == "212.5" and at >= before


def test_replay_prefills_the_past_and_plays_the_future(tmp_path: Path) -> None:
    now = datetime.now(UTC).replace(tzinfo=None)
    rows = {
        "topic": ["a", "a", "a"],
        "t": [now - timedelta(hours=5), now - timedelta(minutes=1), now + timedelta(seconds=0.4)],
        "value": ["too old", "past", "future"],
    }
    pq.write_table(pa.table(rows), tmp_path / "feed.parquet")
    hub = StreamHub()
    hub.ensure("r", "replay", {"path": "feed.parquet"}, tmp_path, retain_hours=1)
    try:
        assert hub.latest("r", "a")[1] == "past"
        assert (
            len(hub.window("r", "a", datetime.now(UTC) - timedelta(hours=6), datetime.now(UTC)))
            == 1
        )
        time.sleep(0.8)
        assert hub.latest("r", "a")[1] == "future"
    finally:
        hub.stop()


def test_replay_without_a_file_is_a_connector_error(tmp_path: Path) -> None:
    with pytest.raises(ConnectorError):
        StreamHub().ensure("r", "replay", {"path": "missing.parquet"}, tmp_path, retain_hours=1)
