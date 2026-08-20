"""A tiny configurable JSON-over-HTTP fixture server for the REST source
integration tests (US1). Serves a `/wells` collection across all four
pagination styles plus a `/wells/{id}` item endpoint — enough to exercise
connectors/rest.py end-to-end without a real API.

Deliberately stdlib-only (http.server in a background thread) so the suite
has no extra test dependency.
"""

from __future__ import annotations

import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

# A small default dataset. `status` is deliberately a mix so filter/facet
# assertions have something to bite on.
DEFAULT_RECORDS: list[dict[str, Any]] = [
    {"id": str(i), "name": f"Well {i}", "status": "active" if i % 2 else "shut_in"}
    for i in range(1, 26)  # 25 rows
]


class _Config:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = list(DEFAULT_RECORDS)
        self.style: str = "page_number"
        self.root: str | None = "data"
        self.page_size: int = 10
        self.infinite: bool = False  # never signal "last page" — only max_pages stops it
        self.request_count: int = 0
        self.last_auth_header: str | None = None
        self.drop_fields: tuple[str, ...] = ()  # fields to omit from every row (probe test)


def _wrap(cfg: _Config, rows: list[dict[str, Any]], extra: dict[str, Any]) -> dict[str, Any] | list:
    rows = [{k: v for k, v in r.items() if k not in cfg.drop_fields} for r in rows]
    if cfg.root is None:
        return rows
    return {cfg.root: rows, **extra}


class _Handler(BaseHTTPRequestHandler):
    cfg: _Config

    def log_message(self, *args: Any) -> None:  # silence test-server logging
        pass

    def _send(self, payload: Any, headers: dict[str, str] | None = None) -> None:
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 (stdlib naming)
        cfg = self.cfg
        cfg.request_count += 1
        cfg.last_auth_header = self.headers.get("Authorization") or self.headers.get("X-API-Key")
        parsed = urlparse(self.path)
        params = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        path = parsed.path

        # Item endpoint: /wells/<id>
        if path.startswith("/wells/"):
            raw_id = path.rsplit("/", 1)[-1]
            match = next((r for r in cfg.records if r["id"] == raw_id), None)
            if match is None:
                self.send_response(404)
                self.end_headers()
                return
            filtered = {k: v for k, v in match.items() if k not in cfg.drop_fields}
            self._send({cfg.root: filtered} if cfg.root else filtered)
            return

        if path != "/wells":
            self.send_response(404)
            self.end_headers()
            return

        size = cfg.page_size
        style = cfg.style

        if style == "page_number":
            page = int(params.get("page", 1))
            start = (page - 1) * size
            rows = cfg.records[start : start + size] if not cfg.infinite else cfg.records[:size]
            self._send(_wrap(cfg, rows, {}))
        elif style == "offset_limit":
            offset = int(params.get("offset", 0))
            rows = cfg.records[offset : offset + size] if not cfg.infinite else cfg.records[:size]
            self._send(_wrap(cfg, rows, {}))
        elif style == "cursor":
            cursor = int(params.get("cursor", 0))
            if cfg.infinite:
                rows = cfg.records[:size]
                nxt: Any = cursor + size
            else:
                rows = cfg.records[cursor : cursor + size]
                nxt = cursor + size if cursor + size < len(cfg.records) else None
            self._send(_wrap(cfg, rows, {"next_cursor": nxt}))
        elif style == "link_header":
            page = int(params.get("page", 1))
            if cfg.infinite:
                rows = cfg.records[:size]
                has_next = True
            else:
                start = (page - 1) * size
                rows = cfg.records[start : start + size]
                has_next = start + size < len(cfg.records)
            headers = {}
            if has_next:
                nxt_url = f"http://{self.headers.get('Host')}/wells?page={page + 1}"
                headers["Link"] = f'<{nxt_url}>; rel="next"'
            self._send(_wrap(cfg, rows, {}), headers=headers)
        else:  # pragma: no cover - misconfiguration
            self.send_response(400)
            self.end_headers()


@contextmanager
def rest_server(**overrides: Any):
    """Start the fixture server on a free port; yields (base_url, cfg).

    Pass config overrides as kwargs (e.g. `style="cursor"`, `infinite=True`,
    `records=[...]`, `drop_fields=("status",)`).
    """
    cfg = _Config()
    for k, v in overrides.items():
        setattr(cfg, k, v)
    handler = type("_BoundHandler", (_Handler,), {"cfg": cfg})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address
        yield f"http://127.0.0.1:{port}", cfg
    finally:
        server.shutdown()
        server.server_close()
