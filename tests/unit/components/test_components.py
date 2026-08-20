"""Logic-component contract + tier-0 launcher.

Exercises the whole pattern end-to-end without a compiled ontology: a fake
engine stands in for the read side, a registered component reads through the
read-only façade and writes its owned store, and the InProcessLauncher wires
the two. Proves the H5-safe invariant — a serializable ComponentJob in, a
serializable ComponentResult out, the engine constructed launcher-side.
"""

from __future__ import annotations

import pyarrow.parquet as pq
import pytest

from henosis.components import (
    ComponentContext,
    ComponentJob,
    ComponentResult,
    InProcessLauncher,
    ReadOnlyEngine,
    get_component,
    register_component,
)
from henosis.components.registry import ComponentNotFound, unregister_component


class _FakeEngine:
    """Stands in for HenosisEngine: one read method and the forbidden write."""

    def traverse(self, start_id, relationship, direction):
        return [{"id": "well:1"}, {"id": "well:2"}]

    def perform_action(self, *a, **k):  # the write the façade must deny
        raise AssertionError("a component must not reach perform_action")


class _AllocationComponent:
    """A worked component: reads via the engine, writes its owned store."""

    def run(self, ctx: ComponentContext) -> ComponentResult:
        eng = ctx.open_engine()
        nodes = eng.traverse(ctx.job.entity_id, "allocated_from", "inbound")
        rows = [{"node": n["id"], "factor": 1.0 / len(nodes)} for n in nodes]
        writer = ctx.output("allocation_results")
        writer.write(rows)
        n = writer.commit()
        return ComponentResult(
            run_id=ctx.job.run_id,
            status="completed",
            output_store="allocation_results",
            rows_written=n,
        )


@pytest.fixture
def registered():
    register_component("allocation", _AllocationComponent)
    yield
    unregister_component("allocation")


def test_job_round_trips_through_json():
    job = ComponentJob(run_id="r1", component="allocation", entity_id="boundary:1")
    assert ComponentJob.from_json(job.to_json()) == job


def test_read_only_engine_allows_reads_denies_writes():
    facade = ReadOnlyEngine(_FakeEngine())
    assert facade.traverse("boundary:1", "allocated_from", "inbound")[0]["id"] == "well:1"
    with pytest.raises(AttributeError, match="write method"):
        _ = facade.perform_action


def test_launcher_runs_component_and_writes_owned_store(registered, tmp_path):
    job = ComponentJob(
        run_id="run-abc",
        component="allocation",
        action="run_allocation",
        entity_type="AllocationBoundary",
        entity_id="boundary:1",
    )
    launcher = InProcessLauncher(_FakeEngine(), tmp_path, output_root=tmp_path / "out")
    result = launcher.launch(job)

    assert result.status == "completed"
    assert result.run_id == "run-abc"
    assert result.output_store == "allocation_results"
    assert result.rows_written == 2

    # The store the component owns is now a real parquet file that a source
    # connection could bind to — the derived-source loop closed.
    written = pq.read_table(tmp_path / "out" / "allocation_results.parquet").to_pylist()
    assert {r["node"] for r in written} == {"well:1", "well:2"}
    assert all(r["factor"] == 0.5 for r in written)


def test_output_commit_is_atomic(tmp_path):
    from henosis.components import OutputWriter

    w = OutputWriter(tmp_path / "s.parquet")
    w.write([{"a": 1}])
    # Nothing on disk until commit — no half-written store for a reader to see.
    assert not (tmp_path / "s.parquet").exists()
    assert not list(tmp_path.glob(".*tmp"))
    assert w.commit() == 1
    assert (tmp_path / "s.parquet").exists()


def test_unknown_component_raises():
    with pytest.raises(ComponentNotFound, match="analytics"):
        get_component("analytics")
