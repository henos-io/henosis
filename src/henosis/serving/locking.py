"""One process-wide lock serialising access to the shared `HenosisEngine`
connection.

`HenosisEngine` wraps a single DuckDB connection with no internal locking (see
serving/api/deps.py), and the combined `serve` process drives that connection
from two sides at once — FastAPI's threadpool for REST routes and the asyncio
event loop for MCP, which calls sync tools inline. DuckDB's Python connection
is not safe under concurrent use.

REST takes it around each engine call (the `get_engine` dependency's wrapper, in
the request's own thread); MCP around each tool's handler call. Never hold it
across a `yield` dependency: its release would wait for a threadpool slot that
the queued requests hold. Non-reentrant, since neither side acquires it twice on
the same call path.
"""

from __future__ import annotations

import threading

engine_lock = threading.Lock()
"""Acquire around any access to the shared engine's DuckDB connection."""
