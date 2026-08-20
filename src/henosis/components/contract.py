"""The component contract: the serializable job, the locally-built context,
the result summary, and the two helpers a handler is handed (a read-only
engine and an atomic output writer). Nothing here imports the engine at
module load — the context holds it as an opaque object typed only under
TYPE_CHECKING — so this module stays a leaf the subprocess/container runner
can import cheaply.
"""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:  # pragma: no cover - typing only
    from henosis.engine.engine import HenosisEngine


# Engine methods that mutate a source system. The read-only facade denies exactly
# this set, so one action can never recurse into another.
_WRITE_METHODS = frozenset({"perform_action"})


def _open_own_engine(project_dir: Path) -> HenosisEngine:
    """Construct a fresh read-only engine session from the compiled ontology
    store — the tier-1/2 path, where no live engine was handed in. Imported
    lazily so this module stays a cheap leaf for the subprocess runner to
    load; a module-level function so tests can substitute it."""
    from henosis.engine.engine import HenosisEngine

    return HenosisEngine(project_dir, read_only=True)


@dataclass(frozen=True)
class ComponentJob:
    """A request to run a logic component. PURE JSON — no engine, no secrets,
    no file handles. This is what `perform_action` mints locally today and
    what a remote control plane will send *down the tunnel* to the data-plane
    agent; the identity of the two is the no-rebuild guarantee.

    `action`/`entity_type`/`entity_id` are set when a component run is
    triggered by an action verb on an entity; all are None for a scheduled
    run. `params` are the already-validated action parameters (JSON scalars).
    """

    run_id: str
    component: str
    action: str | None = None
    entity_type: str | None = None
    entity_id: str | None = None
    params: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> ComponentJob:
        return cls(**data)


@dataclass(frozen=True)
class ComponentResult:
    """A component's serializable summary — the return value in-process, or
    the frame relayed *up the tunnel* in the remote tier. `status` unifies sync and async:
    a blocking tier-0 run returns 'completed'; an async tier-1/2 run returns
    'running' with a `run_id` to poll. `output_store` names the connection now
    holding fresh rows, so a caller knows where the result federated to.
    """

    run_id: str
    status: str  # "completed" | "running" | "failed"
    output_store: str | None = None
    rows_written: int | None = None
    message: str | None = None

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


@runtime_checkable
class LogicComponent(Protocol):
    """What an author implements. Registered via a `henosis.components` entry
    point (or `register_component` in tests). The single method receives the
    context and returns a summary — the same signature in every tier."""

    def run(self, ctx: ComponentContext) -> ComponentResult: ...


class ReadOnlyEngine:
    """A thin façade over the engine that exposes reads and denies writes.

    Proxies every attribute through to the wrapped engine except the
    `_WRITE_METHODS` denylist — so a component can `traverse`/`select`/`get_*`
    the whole ontology in-process (no wire hop) but cannot dispatch another
    action or otherwise mutate a source. A denylist (not a whitelist) keeps new
    read methods available automatically; the only thing ever added to the
    engine's *write* surface is an action, which this already covers.
    """

    def __init__(self, engine: HenosisEngine) -> None:
        self.__dict__["_engine"] = engine

    def __getattr__(self, name: str) -> Any:
        if name in _WRITE_METHODS:
            raise AttributeError(
                f"{name!r} is a write method — logic components get read-only "
                f"engine access (they may not dispatch actions)"
            )
        return getattr(self._engine, name)

    def __setattr__(self, name: str, value: Any) -> None:  # pragma: no cover - guard
        raise AttributeError("ReadOnlyEngine is immutable")


class OutputWriter:
    """Writes a component's output to a parquet file it *owns*, atomically.

    Rows are staged to a sibling temp file and `commit()` renames it over the
    target with `os.replace` (atomic on POSIX/Windows), so a crashed run never
    leaves a half-written store for the federating read side to pick up. The
    target path is where a same-named source connection (e.g. a
    `parquet_directory`) is bound, closing the derived-source loop.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._rows: list[dict[str, Any]] = []
        self._committed = False

    def write(self, rows: list[dict[str, Any]]) -> None:
        """Stage rows for the eventual atomic commit."""
        self._rows.extend(rows)

    def commit(self) -> int:
        """Flush staged rows to parquet atomically; returns the row count."""
        import pyarrow as pa
        import pyarrow.parquet as pq

        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        table = pa.Table.from_pylist(self._rows)
        pq.write_table(table, tmp)
        os.replace(tmp, self.path)
        self._committed = True
        return len(self._rows)


class ComponentContext:
    """Built by the launcher in the same process/venv/container as the handler,
    next to the connections — never serialized. It hands the handler its engine
    (via `open_engine`) and its output store (via `output`).

    In tier 0 the launcher passes the already-open serving engine and
    `open_engine` returns a read-only façade over it. In tier 1/2 the launcher
    would pass `engine=None` and a future `open_engine` constructs a fresh
    session from the compiled ontology store — the same code path the CLI uses
    — so the handler is identical either way. Only tier 0 is wired today.
    """

    def __init__(
        self,
        job: ComponentJob,
        project_dir: Path,
        *,
        engine: HenosisEngine | None = None,
        output_root: Path | None = None,
    ) -> None:
        self.job = job
        self.project_dir = project_dir
        self._engine = engine
        self._owns_engine = False
        # Component-owned stores live under the project by default; a store
        # name maps to `<output_root>/<store>.parquet`.
        self._output_root = output_root or (project_dir / "components")

    def open_engine(self, *, read_only: bool = True) -> ReadOnlyEngine:
        """Return the read-only engine the handler queries with.

        Tier 0: the launcher passed the live serving engine, wrapped here.
        Tier 1/2: no engine was passed, so the context constructs its *own*
        read-only session from the compiled ontology store — the same code
        path the CLI uses. Identical handler code either way; the isolated
        session is what makes the tier-1 subprocess (its own uv venv, its own
        engine pin) independent of the serving process. A non-read-only request
        is refused — writes go through `output`, never the engine."""
        if not read_only:
            raise NotImplementedError(
                "components get read-only engine access; write via ctx.output(...)"
            )
        if self._engine is None:
            self._engine = _open_own_engine(self.project_dir)
            self._owns_engine = True
        return ReadOnlyEngine(self._engine)

    def close(self) -> None:
        """Release an engine the context constructed itself (tier 1/2). A
        launcher-supplied engine (tier 0) is owned by the launcher and left
        open."""
        if self._owns_engine and self._engine is not None:
            self._engine.close()
            self._engine = None
            self._owns_engine = False

    def output(self, store: str) -> OutputWriter:
        """An atomic writer for the component-owned store `store`."""
        return OutputWriter(self._output_root / f"{store}.parquet")
