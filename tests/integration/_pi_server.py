"""A tiny stdlib PI Web API fixture server for the pi_web_api connector tests.

Serves just enough of PI Web API to exercise connectors/pi_web_api.py end to
end without a real PI server:

  * GET /                          -> the service Links object (health probe)
  * GET /points?nameFilter=<tag>   -> {Items:[{WebId, Name}]} (tag -> WebId)
  * GET /streams/<webId>/recorded  -> {Items:[{Timestamp, Value, Good}]}
  * GET /streams/<webId>/value     -> {Timestamp, Value, Good} (latest)

Deliberately stdlib-only (http.server in a background thread), like
_rest_server.py, so the suite needs no extra dependency.
"""

from __future__ import annotations

import json
import threading
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse


class _Config:
    def __init__(self) -> None:
        # Known PI points: tag name -> WebId. A nameFilter miss returns no
        # Items (→ ConnectorError "PI point not found" in the connector).
        self.points: dict[str, str] = {
            "MOOMBA.WELL_1.GAS_RATE": "WID_GAS_1",
            "MOOMBA.WELL_1.THP": "WID_THP_1",
        }
        self.days: int = 5           # recorded points returned per tag
        self.base_value: float = 400_000.0
        self.latest_good: bool = True  # False => latest value is bad-quality (NULL)
        self.request_count: int = 0
        self.last_auth_header: str | None = None

    def series(self, web_id: str) -> list[dict[str, Any]]:
        start = datetime.now(UTC).replace(microsecond=0) - timedelta(days=self.days)
        return [
            {
                "Timestamp": (start + timedelta(days=i)).isoformat(),
                "Value": self.base_value + i * 1000.0,
                "Good": True,
            }
            for i in range(self.days)
        ]


class _Handler(BaseHTTPRequestHandler):
    cfg: _Config

    def log_message(self, *args: Any) -> None:  # silence test-server logging
        pass

    def _send(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 (stdlib naming)
        cfg = self.cfg
        cfg.request_count += 1
        cfg.last_auth_header = self.headers.get("Authorization")
        parsed = urlparse(self.path)
        params = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        path = parsed.path.rstrip("/")

        if path in ("", "/piwebapi"):  # service root — the health probe
            self._send({"Links": {"Self": "pi-web-api", "System": "system"}})
            return

        if path.endswith("/points"):
            tag = params.get("nameFilter", "")
            web_id = cfg.points.get(tag)
            items = [{"WebId": web_id, "Name": tag}] if web_id else []
            self._send({"Items": items})
            return

        if path.endswith("/recorded") and "/streams/" in path:
            web_id = path.split("/streams/", 1)[1].rsplit("/", 1)[0]
            self._send({"Items": cfg.series(web_id)})
            return

        if path.endswith("/value") and "/streams/" in path:
            latest = cfg.series("")[-1]
            latest = {**latest, "Good": cfg.latest_good}
            self._send(latest)
            return

        self._send({"Errors": ["not found"]}, status=404)


@contextmanager
def pi_server(**overrides: Any):
    """Start the fixture PI Web API server on a free port; yields (base_url, cfg).

    Pass config overrides as kwargs (e.g. `points={...}`, `days=10`,
    `latest_good=False`)."""
    cfg = _Config()
    for k, v in overrides.items():
        setattr(cfg, k, v)
    handler = type("_BoundHandler", (_Handler,), {"cfg": cfg})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        _, port = server.server_address
        yield f"http://127.0.0.1:{port}", cfg
    finally:
        server.shutdown()
        server.server_close()
