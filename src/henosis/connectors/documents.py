"""Document byte retrieval, by connection type.

A byte-store connection holds document content rather than queryable rows, so
it is never ATTACHed to DuckDB (`registry.attach_all_connections` skips types
listed in `READER_TYPES`). Adding a store means one reader here, taking the
connection config and an already-template-resolved relative path and returning
bytes. `${VAR}` templates resolve only at access time via
`security/credentials.py`.

Readers raise `FileNotFoundError` (no document there) and `ValueError` (bad
config, traversal, or size); the engine maps them to its `DocumentNotFound` and
`ValueError` catalogue entries.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

MAX_DOCUMENT_BYTES = 50 * 1024 * 1024


def _read_file(config: dict[str, Any], relative_path: str, project_dir: Path) -> bytes:
    raw_base = config.get("path")
    if not raw_base:
        raise ValueError("file connection config has no 'path'")
    base = Path(raw_base)
    if not base.is_absolute():
        base = project_dir / base
    base = base.resolve()

    resolved = (base / relative_path).resolve()
    if not resolved.is_relative_to(base):
        raise ValueError(f"document path {relative_path!r} escapes the connection's base directory")
    if not resolved.is_file():
        raise FileNotFoundError(str(resolved))
    if resolved.stat().st_size > MAX_DOCUMENT_BYTES:
        raise ValueError(
            f"document exceeds the {MAX_DOCUMENT_BYTES}-byte content cap "
            f"({resolved.stat().st_size} bytes)"
        )
    return resolved.read_bytes()


_READERS: dict[str, Callable[[dict[str, Any], str, Path], bytes]] = {
    "file": _read_file,
}

READER_TYPES = frozenset(_READERS)


def read_document(
    connection_type: str, config: dict[str, Any], relative_path: str, project_dir: Path
) -> bytes:
    reader = _READERS.get(connection_type)
    if reader is None:
        raise NotImplementedError(
            f"no document reader for connection type {connection_type!r} "
            f"(available: {sorted(_READERS)}) — add one in connectors/documents.py"
        )
    return reader(config, relative_path, project_dir)
