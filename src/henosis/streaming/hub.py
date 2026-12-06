"""The stream hub: one per project, holding each topic's recent readings and fanning
new ones out to listeners (the SSE endpoint).

Sources run in daemon threads and call `publish`; reads take a short lock. A
source starts the first time anything needs its connection, so CLI and agent
reads work without `serve`, and a replay source prefills its retain window on
start.
"""

from __future__ import annotations

import re
import threading
from bisect import bisect_left, bisect_right
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from henosis.engine.types import ConnectorError

STREAM_TYPES = frozenset({"mqtt", "replay"})


@dataclass(frozen=True)
class Message:
    connection: str
    topic: str
    at: datetime
    value: Any


class StreamSource(Protocol):
    def start(self, hub: StreamHub) -> None: ...
    def stop(self) -> None: ...


class _Series:
    """One topic's readings in time order, trimmed to the retain window."""

    def __init__(self) -> None:
        self.times: list[datetime] = []
        self.values: list[Any] = []

    def add(self, at: datetime, value: Any, keep_from: datetime) -> None:
        if not self.times or at >= self.times[-1]:
            self.times.append(at)
            self.values.append(value)
        else:  # out of order: insert in place
            i = bisect_right(self.times, at)
            self.times.insert(i, at)
            self.values.insert(i, value)
        cut = bisect_left(self.times, keep_from)
        if cut > 1024 or (cut and cut * 4 > len(self.times)):
            del self.times[:cut]
            del self.values[:cut]


class StreamHub:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._series: dict[tuple[str, str], _Series] = {}
        self._retain: dict[str, timedelta] = {}
        self._sources: dict[str, StreamSource] = {}
        self._listeners: list[Callable[[Message], None]] = []

    def ensure(
        self,
        name: str,
        connection_type: str,
        config: dict[str, Any],
        project_dir: Path,
        retain_hours: float,
    ) -> None:
        """Start the named source if it isn't running; widen its retain window if needed."""
        with self._lock:
            retain = timedelta(hours=retain_hours)
            self._retain[name] = max(self._retain.get(name, retain), retain)
            if name in self._sources:
                return
            source = make_source(name, connection_type, config, project_dir)
            self._sources[name] = source
        try:
            source.start(self)
        except Exception:
            with self._lock:  # let the next read retry
                self._sources.pop(name, None)
            raise

    def retain(self, connection: str) -> timedelta:
        return self._retain.get(connection, timedelta(hours=24))

    def publish(self, msg: Message) -> None:
        at = msg.at if msg.at.tzinfo else msg.at.replace(tzinfo=UTC)
        keep_from = datetime.now(UTC) - self.retain(msg.connection)
        if at < keep_from:
            return
        msg = Message(msg.connection, msg.topic, at, msg.value)
        with self._lock:
            self._series.setdefault((msg.connection, msg.topic), _Series()).add(
                at, msg.value, keep_from
            )
            listeners = list(self._listeners)
        for listener in listeners:
            listener(msg)

    def latest(self, connection: str, topic: str) -> tuple[datetime, Any] | None:
        """The newest reading at or before now (a replay may hold future ones)."""
        now = datetime.now(UTC)
        with self._lock:
            s = self._series.get((connection, topic))
            if s is None:
                return None
            i = bisect_right(s.times, now)
            return (s.times[i - 1], s.values[i - 1]) if i else None

    def window(
        self, connection: str, topic: str, from_: datetime, to: datetime
    ) -> list[tuple[datetime, Any]]:
        from_, to = _aware(from_), min(_aware(to), datetime.now(UTC))
        with self._lock:
            s = self._series.get((connection, topic))
            if s is None:
                return []
            lo, hi = bisect_left(s.times, from_), bisect_right(s.times, to)
            return list(zip(s.times[lo:hi], s.values[lo:hi], strict=True))

    def topics(self, connection: str) -> list[str]:
        with self._lock:
            return [t for c, t in self._series if c == connection]

    def subscribe(self, listener: Callable[[Message], None]) -> Callable[[], None]:
        with self._lock:
            self._listeners.append(listener)

        def unsubscribe() -> None:
            with self._lock:
                if listener in self._listeners:
                    self._listeners.remove(listener)

        return unsubscribe

    def stop(self) -> None:
        with self._lock:
            sources = list(self._sources.values())
            self._sources.clear()
        for source in sources:
            source.stop()


def _aware(t: datetime) -> datetime:
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def make_source(
    name: str, connection_type: str, config: dict[str, Any], project_dir: Path
) -> StreamSource:
    if connection_type == "replay":
        from henosis.streaming.replay import ReplaySource

        return ReplaySource(name, config, project_dir)
    if connection_type == "mqtt":
        from henosis.streaming.mqtt import MqttSource

        return MqttSource(name, config)
    raise ConnectorError(f"connection {name!r} of type {connection_type!r} is not a stream")


_hubs: dict[Path, StreamHub] = {}
_hubs_lock = threading.Lock()


def hub_for(project_dir: Path) -> StreamHub:
    """The project's hub, shared by every engine in this process."""
    key = Path(project_dir).resolve()
    with _hubs_lock:
        if key not in _hubs:
            _hubs[key] = StreamHub()
        return _hubs[key]


_PLACEHOLDER = re.compile(r"\{(entity_id|raw_id|property)\}")


def topic_pattern(template: str, property: str) -> re.Pattern[str]:
    """A regex matching the topics `template` expands to for `property`, capturing the id."""
    parts: list[str] = []
    pos = 0
    for m in _PLACEHOLDER.finditer(template):
        parts.append(re.escape(template[pos : m.start()]))
        key = m.group(1)
        parts.append(re.escape(property) if key == "property" else f"(?P<{key}>[^/]+)")
        pos = m.end()
    parts.append(re.escape(template[pos:]))
    return re.compile("".join(parts) + r"\Z")


def expand_topic(template: str, entity_id: str, raw_id: str, property: str) -> str:
    return (
        template.replace("{entity_id}", entity_id)
        .replace("{raw_id}", raw_id)
        .replace("{property}", property)
    )
