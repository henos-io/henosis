"""MQTT source: subscribes to a broker and publishes each message into the hub.

Connection config: `host`, `port` (1883), `topics` (subscription filters,
default ["#"]), optional `username`/`password`, `tls` (false), and `payload`:
`json` (default) reads `{"value": ..., "t": <ISO time or epoch seconds>}`, or an object
holding several observations (`{"t": ..., "position": ..., "speed": ...}`, each picked by a
binding's `field`); `t` is optional (receipt time otherwise). `raw` takes the payload text
as the value.
Needs the `streaming` extra (paho-mqtt).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from henosis.engine.types import ConnectorError

if TYPE_CHECKING:
    from henosis.streaming.hub import StreamHub


def parse_payload(payload: bytes, mode: str) -> tuple[datetime, Any]:
    """(time, value) from one message; receipt time when the payload carries none."""
    now = datetime.now(UTC)
    text = payload.decode("utf-8", errors="replace")
    if mode == "raw":
        return now, text
    try:
        body = json.loads(text)
    except json.JSONDecodeError:
        return now, text
    if not isinstance(body, dict):
        return now, body
    if "value" in body:
        value = body["value"]
        if isinstance(value, dict | list):
            value = json.dumps(value)  # e.g. a GeoJSON position
    else:  # several observations in one message; bindings pick theirs by `field`
        value = {k: v for k, v in body.items() if k not in ("t", "time", "timestamp")}
    t = body.get("t", body.get("time", body.get("timestamp")))
    if isinstance(t, int | float):
        return datetime.fromtimestamp(t, UTC), value
    if isinstance(t, str):
        try:
            at = datetime.fromisoformat(t.replace("Z", "+00:00"))
            return (at if at.tzinfo else at.replace(tzinfo=UTC)), value
        except ValueError:
            pass
    return now, value


class MqttSource:
    def __init__(self, name: str, config: dict[str, Any]) -> None:
        if not config.get("host"):
            raise ConnectorError(f"mqtt connection {name!r} needs a `host`")
        self.name = name
        self.config = config
        self._client: Any = None

    def start(self, hub: StreamHub) -> None:
        from henosis.streaming.hub import Message

        try:
            import paho.mqtt.client as mqtt
        except ImportError as e:
            raise ConnectorError(
                f"mqtt connection {self.name!r} needs paho-mqtt: "
                "pip install 'henosis-engine[streaming]'"
            ) from e

        cfg = self.config
        mode = str(cfg.get("payload", "json"))
        topics = cfg.get("topics") or ["#"]
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"henosis-{self.name}")
        if cfg.get("username"):
            client.username_pw_set(str(cfg["username"]), cfg.get("password"))
        if cfg.get("tls"):
            client.tls_set()

        def on_connect(c: Any, _u: Any, _f: Any, reason: Any, _p: Any) -> None:
            for t in topics:
                c.subscribe(str(t))

        def on_message(_c: Any, _u: Any, msg: Any) -> None:
            at, value = parse_payload(msg.payload, mode)
            hub.publish(Message(self.name, msg.topic, at, value))

        client.on_connect = on_connect
        client.on_message = on_message
        try:
            client.connect_async(str(cfg["host"]), int(cfg.get("port", 1883)))
        except OSError as e:
            raise ConnectorError(f"mqtt connection {self.name!r}: {e}") from e
        client.loop_start()  # reconnects on its own
        self._client = client

    def stop(self) -> None:
        if self._client is not None:
            self._client.loop_stop()
            self._client.disconnect()
            self._client = None
