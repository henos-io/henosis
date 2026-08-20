"""One process-wide lock serialising access to the shared `HenosisEngine`
connection.

`HenosisEngine` wraps a single DuckDB connection with no internal locking
(see serving/api/deps.py). That's fine for a lone stdio MCP session, but
the combined `serve` process drives that one connection from two sides at
once — FastAPI's threadpool (REST routes) and the asyncio event loop
(MCPServer calls sync tools inline, not in a worker thread) — and DuckDB's
Python connection is not safe under concurrent use. Both sides acquire
this lock exactly once per unit of work (REST: for the request, via the
`get_engine` dependency; MCP: around each tool's handler call), so they
serialise against each other. Non-reentrant is correct: neither side
acquires it twice on the same call path.

This trades request-level concurrency for correctness. A future
connection-pool / per-caller DuckDB cursor design would remove the need to
serialise across surfaces.
"""

from __future__ import annotations

import threading

engine_lock = threading.Lock()
"""Acquire around any access to the shared engine's DuckDB connection."""
