"""GET /v1/stream — server-sent events for a type's streamed observations.

Sends the latest buffered reading of each matching topic, then each new reading
as it arrives: `data: {"id", "property", "at", "value"}`. With `snapshot=true`
it sends the latest readings and closes. The engine is used
only to resolve the bindings, so an open stream never holds the engine lock.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse

from henosis.engine.engine import _MISSING, StreamBinding, _cast_stream, latest_stream_reading
from henosis.engine.types import HenosisError
from henosis.serving.api.deps import status_for
from henosis.serving.locking import engine_lock
from henosis.streaming.hub import Message, hub_for

router = APIRouter(tags=["stream"])
_KEEPALIVE_S = 15.0


def _event(b: StreamBinding, entity_id: str, at: Any, value: Any) -> str:
    body = {
        "id": entity_id,
        "property": b.property,
        "at": at.isoformat(),
        "value": value,
    }
    return f"data: {json.dumps(body)}\n\n"


@router.get("/stream")
async def stream(
    request: Request, type: str, properties: str | None = None, snapshot: bool = False
) -> StreamingResponse:
    engine = request.app.state.engine
    names = [p.strip() for p in properties.split(",") if p.strip()] if properties else None

    def resolve() -> list[StreamBinding]:
        with engine_lock:
            return engine.stream_bindings(type, names)

    try:
        bindings = await run_in_threadpool(resolve)
    except HenosisError as e:
        name = e.__class__.__name__
        raise HTTPException(
            status_code=status_for(name), detail={"error": name, "message": str(e)}
        ) from e
    if not bindings:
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
            while not snapshot and not await request.is_disconnected():
                try:
                    yield await asyncio.wait_for(queue.get(), _KEEPALIVE_S)
                except TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            unsubscribe()

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
