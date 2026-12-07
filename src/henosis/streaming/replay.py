"""Replay source: plays a recorded feed as if it were live.

`path` (relative to the project) is a Parquet file with columns `topic`
(VARCHAR), `t` (TIMESTAMP, UTC) and `value` (VARCHAR, or any type). On start,
readings from the last retain window are loaded at once; later ones are
published when the clock reaches their `t`, so a recording made ahead of time
plays out in real time.
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from henosis.engine.types import ConnectorError

if TYPE_CHECKING:
    from henosis.streaming.hub import StreamHub


class ReplaySource:
    def __init__(self, name: str, config: dict[str, Any], project_dir: Path) -> None:
        path = config.get("path")
        if not path:
            raise ConnectorError(f"replay connection {name!r} needs a `path` to a Parquet file")
        self.name = name
        self.path = (project_dir / path).resolve()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self, hub: StreamHub) -> None:
        from henosis.streaming.hub import Message

        if not self.path.is_file():
            raise ConnectorError(f"replay connection {self.name!r}: no file at {self.path}")
        import pyarrow.compute as pc
        import pyarrow.parquet as pq

        table = pq.read_table(self.path, columns=["topic", "t", "value"])
        table = table.take(pc.sort_indices(table, sort_keys=[("t", "ascending")]))
        topics = table.column("topic").to_pylist()
        times = [_utc(t) for t in table.column("t").to_pylist()]
        values = table.column("value").to_pylist()

        now = datetime.now(UTC)
        keep_from = now - hub.retain(self.name)
        start = 0
        for i, at in enumerate(times):
            if at > now:
                break
            start = i + 1
            if at >= keep_from:
                hub.publish(Message(self.name, topics[i], at, values[i]))

        def play() -> None:
            for i in range(start, len(times)):
                wait = (times[i] - datetime.now(UTC)).total_seconds()
                if wait > 0 and self._stop.wait(wait):
                    return
                hub.publish(Message(self.name, topics[i], times[i], values[i]))

        self._thread = threading.Thread(target=play, name=f"replay:{self.name}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()


def _utc(t: datetime) -> datetime:
    return t.replace(tzinfo=UTC) if t.tzinfo is None else t.astimezone(UTC)
