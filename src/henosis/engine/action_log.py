"""Append-only log of action requests and their outcomes.

One JSON line per state change (requested, approved, rejected, done, failed);
a request's current state is its last line. Kept in the project's `.henosis/`
directory beside the compiled ontology, so it survives restarts.
"""

from __future__ import annotations

import json
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

LOG_SUBPATH = Path(".henosis") / "action_log.jsonl"


def now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class ActionLog:
    def __init__(self, project_dir: Path) -> None:
        self.path = Path(project_dir) / LOG_SUBPATH
        self._lock = threading.Lock()

    def new_id(self) -> str:
        return "req-" + uuid.uuid4().hex[:12]

    def write(self, record: dict[str, Any]) -> dict[str, Any]:
        """Append the full current state of one request."""
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(record, default=str) + "\n")
        return record

    def _current(self) -> dict[str, dict[str, Any]]:
        if not self.path.exists():
            return {}
        out: dict[str, dict[str, Any]] = {}
        with self._lock, self.path.open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    rec = json.loads(line)
                    out[rec["id"]] = rec
        return out

    def get(self, request_id: str) -> dict[str, Any] | None:
        return self._current().get(request_id)

    def list(
        self,
        status: str | None = None,
        subject_id: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        rows = [
            r
            for r in self._current().values()
            if (status is None or r.get("status") == status)
            and (subject_id is None or r.get("subject_id") == subject_id)
        ]
        rows.sort(key=lambda r: r.get("updated_at") or "", reverse=True)
        return rows[:limit]
