"""Env-gated per-call instrumentation for the engine MCP server.

When ``HENOSIS_BENCH_LOG=<path>`` is set, every tool call appends one JSONL
line — ``{run_id, ts, server, tool, args, result_bytes, engine_ms,
serialization_ms, is_error}`` — so the benchmark harness can decompose cost
and latency it cannot see from the model's side. Result
*token* counts are NOT computed here (that needs the model/API key); the
harness fills them in during post-processing from ``result_bytes`` context
(bench/tokens.py).

OFF by default → zero overhead in normal serving: `enabled()` is a single
env check and, when unset, `_safe` takes exactly its original path. The
engine-vs-serialization latency split works by having `_asdict` accumulate
its own time into a context var that `record()` reads back.
"""

from __future__ import annotations

import contextvars
import json
import os
import time
from typing import Any

BENCH_LOG_ENV = "HENOSIS_BENCH_LOG"
RUN_ID_ENV = "HENOSIS_BENCH_RUN_ID"

# Per-call accumulator of dataclass-serialization time (ms). Reset at the start
# of each `_safe` call; `_asdict` adds to it; `record()` reads it to split
# engine time from serialization time.
_serialization_ms: contextvars.ContextVar[float] = contextvars.ContextVar(
    "_henosis_bench_ser_ms", default=0.0
)


def enabled() -> bool:
    """True iff the benchmark log path is set. Cheap — one env lookup."""
    return bool(os.environ.get(BENCH_LOG_ENV))


def begin() -> None:
    """Reset the per-call serialization accumulator (call at `_safe` entry)."""
    _serialization_ms.set(0.0)


def add_serialization_ms(ms: float) -> None:
    """Accumulate serialization time for the current call (called by `_asdict`)."""
    _serialization_ms.set(_serialization_ms.get() + ms)


def record(
    *,
    server: str,
    tool: str | None,
    args: dict[str, Any] | None,
    result: Any,
    total_ms: float,
    is_error: bool,
) -> None:
    """Append one JSONL record for a completed call. No-op if the env var is
    unset (defensive; callers already guard with `enabled()`)."""
    path = os.environ.get(BENCH_LOG_ENV)
    if not path:
        return
    try:
        if result is None:
            result_bytes = 0
        else:
            result_bytes = len(json.dumps(result, default=str).encode("utf-8"))
    except (TypeError, ValueError):
        result_bytes = 0
    ser_ms = _serialization_ms.get()
    line = {
        "run_id": os.environ.get(RUN_ID_ENV, ""),
        "ts": time.time(),
        "server": server,
        "tool": tool,
        "args": args or {},
        "result_bytes": result_bytes,
        "engine_ms": round(max(0.0, total_ms - ser_ms), 3),
        "serialization_ms": round(ser_ms, 3),
        "is_error": is_error,
    }
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(line, default=str) + "\n")
