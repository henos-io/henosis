"""GET /v1/stream — server-sent events for a type's streamed observations.

Sends the latest reading of each matching topic or Parquet file, then each new reading
as it arrives: `data: {"id", "property", "at", "value"}`. Topics come through the hub;
files are checked every few seconds and only rows newer than the last sent are read.
With `snapshot=true` it sends the latest readings and closes. The engine is used
only to resolve the bindings, so an open stream never holds the engine lock.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator
from typing import Any

import duckdb
from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse

from henosis.engine.engine import (
    _MISSING,
    FileWatch,
    StreamBinding,
    _cast_stream,
    latest_stream_reading,
)
from henosis.engine.types import HenosisError
from henosis.serving.api.deps import status_for
from henosis.serving.locking import engine_lock
from henosis.streaming.hub import Message, hub_for

router = APIRouter(tags=["stream"])
_KEEPALIVE_S = 15.0
_WATCH_S = 2.0


def _event(b: StreamBinding | FileWatch, entity_id: str, at: Any, value: Any) -> str:
    body = {
        "id": entity_id,
        "property": b.property,
        "at": at.isoformat(),
        "value": value,
    }
    return f"data: {json.dumps(body)}\n\n"


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _rows(path: str, w: FileWatch, after: Any) -> list[tuple[Any, Any]]:
    """Rows newer than `after`, oldest first; with no `after`, just the newest."""
    ts, val = _quote(w.ts_col), _quote(w.val_col)
    sql = f"SELECT {ts}, {val} FROM read_parquet(?)"
    sql += f" WHERE {ts} > ? ORDER BY 1" if after is not None else " ORDER BY 1 DESC LIMIT 1"
    con = duckdb.connect()
    try:
        return con.execute(sql, [path, after] if after is not None else [path]).fetchall()
    except duckdb.Error:
        return []
    finally:
        con.close()


class _FileWatcher:
    """New rows in watched files since the last scan, found by modification time."""

    def __init__(self, watches: list[FileWatch]) -> None:
        self.files = [(w, path, eid) for w in watches for path, eid in w.files.items()]
        self.seen: dict[str, tuple[int, Any]] = {}

    def scan(self) -> list[str]:
        out: list[str] = []
        for w, path, eid in self.files:
            try:
                mtime = os.stat(path).st_mtime_ns
            except OSError:
                continue
            before, last = self.seen.get(path, (None, None))
            if before == mtime:
                continue
            rows = _rows(path, w, last)
            self.seen[path] = (mtime, rows[-1][0] if rows else last)
            out += [_event(w, eid, at, _cast_stream(v, w.value_type)) for at, v in rows if at]
        return out


@router.get("/stream")
async def stream(
    request: Request, type: str, properties: str | None = None, snapshot: bool = False
) -> StreamingResponse:
    engine = request.app.state.engine
    names = [p.strip() for p in properties.split(",") if p.strip()] if properties else None

    def resolve() -> tuple[list[StreamBinding], list[FileWatch]]:
        with engine_lock:
            return engine.stream_bindings(type, names), engine.file_watches(type, names)

    try:
        bindings, watches = await run_in_threadpool(resolve)
    except HenosisError as e:
        name = e.__class__.__name__
        raise HTTPException(
            status_code=status_for(name), detail={"error": name, "message": str(e)}
        ) from e
    if not bindings and not watches:
        raise HTTPException(
            status_code=404,
            detail={"error": "FieldNotFound", "message": f"{type!r} has no streamed observations"},
        )

    hub = hub_for(engine._project_dir)
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[str] = asyncio.Queue(maxsize=10_000)

    def listener(msg: Message) -> None:
        for b in bindings:
            if msg.connection != b.connection or not (eid := b.entity_id(msg.topic)):
                continue
            value = b.value(msg.value)  # one message may carry several observations
            if value is not _MISSING:
                event = _event(b, eid, msg.at, value)

                def push(e: str = event) -> None:
                    if not queue.full():
                        queue.put_nowait(e)

                loop.call_soon_threadsafe(push)

    unsubscribe = hub.subscribe(listener)

    async def events() -> AsyncIterator[str]:
        try:
            for b in bindings:
                for topic in hub.topics(b.connection):
                    eid = b.entity_id(topic)
                    reading = eid and latest_stream_reading(hub, b.connection, topic, b.field)
                    if eid and reading:
                        yield _event(b, eid, reading[0], _cast_stream(reading[1], b.value_type))
            files = _FileWatcher(watches)
            for e in await run_in_threadpool(files.scan):
                yield e
            idle = 0.0
            wait = _WATCH_S if files.files else _KEEPALIVE_S
            while not snapshot and not await request.is_disconnected():
                try:
                    yield await asyncio.wait_for(queue.get(), wait)
                    continue
                except TimeoutError:
                    idle += wait
                found = await run_in_threadpool(files.scan) if files.files else []
                for e in found:
                    yield e
                if found:
                    idle = 0.0
                elif idle >= _KEEPALIVE_S:
                    idle = 0.0
                    yield ": keep-alive\n\n"
        finally:
            unsubscribe()

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
