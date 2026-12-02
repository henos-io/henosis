"""More concurrent requests than FastAPI's worker threads must all complete.

Regression: `get_engine` once held the engine lock across a `yield`, and its release
needed a free worker thread that the queued requests held, so the server deadlocked.
"""

from __future__ import annotations

import socket
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import uvicorn

from henosis.serving.api.app import create_app


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_burst_beyond_the_threadpool_does_not_deadlock(project_dir: Path) -> None:
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(create_app(project_dir), port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.05)

        def get(_: int) -> int:
            url = f"http://127.0.0.1:{port}/v1/types"
            with urllib.request.urlopen(url, timeout=20) as r:
                return r.status

        with ThreadPoolExecutor(100) as pool:
            codes = list(pool.map(get, range(100)))
        assert codes == [200] * 100
    finally:
        server.should_exit = True
        thread.join(timeout=10)
