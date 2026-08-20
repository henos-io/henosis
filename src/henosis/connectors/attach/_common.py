"""Helpers shared by more than one built-in connector module. Kept out of
the individual mechanism modules so a new connector can reuse them without
importing a sibling."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def require_url(config: dict[str, Any], type_name: str) -> str:
    url = config.get("url")
    if not url:
        raise OSError(f"{type_name} connection requires a 'url' (the service endpoint)")
    return str(url).rstrip("/")


def resolve_base_path(config: dict[str, Any], project_dir: Path) -> Path:
    path = Path(str(config.get("path") or "."))
    return path if path.is_absolute() else project_dir / path
