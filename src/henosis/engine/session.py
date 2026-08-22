"""Opens the engine's DuckDB session: `ontology.duckdb` (read-only) as the
main connection, with every declared connection ATTACHed into it.

DuckDB resolves unqualified table names against the session's own default
catalog — verified empirically that a read-only-opened connection can
still host further ATTACHed databases — so hosting ontology.duckdb as
that default catalog means every existing store.py query keeps working
unchanged; source tables are reached via `<connection_name>.<table>`.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import duckdb

from henosis.connectors import registry
from henosis.connectors.duckdb_ext import AttachedConnection
from henosis.ontology import store


@dataclass
class EngineSession:
    con: duckdb.DuckDBPyConnection
    attached: dict[str, AttachedConnection]
    project_dir: Path

    def close(self) -> None:
        for attached in self.attached.values():
            try:
                attached.close()
            except Exception:  # noqa: BLE001 — best-effort teardown, never fatal
                pass
        self.con.close()


def open_session(project_dir: Path, *, read_only: bool = True) -> EngineSession:
    con = store.open_store(store.default_ontology_path(project_dir), read_only=read_only)
    try:
        attached = registry.attach_all_connections(con, project_dir)
    except Exception:
        con.close()
        raise
    return EngineSession(con=con, attached=attached, project_dir=project_dir)
