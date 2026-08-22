"""One process-wide lock serialising access to the shared `HenosisEngine`
connection.

`HenosisEngine` wraps a single DuckDB connection with no internal locking (see
serving/api/deps.py), and the combined `serve` process drives that connection
from two sides at once — FastAPI's threadpool for REST routes and the asyncio
event loop for MCP, which calls sync tools inline. DuckDB's Python connection
is not safe under concurrent use.

Both sides acquire this lock exactly once per unit of work: REST for the
request via the `get_engine` dependency, MCP around each tool's handler call.
Non-reentrant, since neither side acquires it twice on the same call path.
"""

from __future__ import annotations

import threading

engine_lock = threading.Lock()
"""Acquire around any access to the shared engine's DuckDB connection."""
