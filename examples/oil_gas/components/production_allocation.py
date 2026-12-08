"""Production-allocation logic component: share measured volume down the gathering network.

Each node's basis is its latest `gas_rate`; its allocation factor is its basis
over the sum of its siblings' bases, and its allocated volume is that factor
times its parent's volume. The walk recurses from the plant down, so each
level's allocation becomes the next level's parent volume.

Writes `network_allocation.parquet`, a store it owns, read back through a
`parquet` connection.
"""

from __future__ import annotations

from henosis.components import ComponentContext, ComponentResult

# The relationship that defines an allocation parent's sibling sub-tree, and the
# observation used as each node's basis. Both are ordinary ontology names the
# component author knows from their own YAML — no engine internals.
_CHILDREN_REL = "contains"
_BASIS_OBS = "gas_rate"
_PARENT_TOTAL_OBS = "metered_gas"
_OUTPUT_STORE = "network_allocation"


def _basis(engine, node_id: str) -> float:
    """This node's producing-capacity basis for the day, or 0.0 with no data."""
    try:
        obs = engine.get_latest_observation(node_id, _BASIS_OBS)
    except Exception:
        return 0.0
    return float(obs.value) if obs is not None and obs.value is not None else 0.0


def _children(engine, node_id: str) -> list[str]:
    """Ids of the node's allocation children (its sibling sub-tree)."""
    rel = engine.get_relationships(node_id, _CHILDREN_REL)
    return [r.id for r in rel.related]


def _allocate(engine, node_id: str, volume: float, out: list[dict]) -> None:
    """Split `volume` across `node_id`'s children pro-rata to their basis, then
    recurse into each child with its allocated share as the next parent volume.
    A leaf (no children) is a terminal allocation target and records its volume."""
    children = _children(engine, node_id)
    if not children:
        return
    bases = {c: _basis(engine, c) for c in children}
    total_basis = sum(bases.values())
    if total_basis <= 0:
        return
    for child, basis in bases.items():
        factor = basis / total_basis
        allocated = factor * volume
        out.append(
            {
                "parent": node_id,
                "node": child,
                "basis": basis,
                "allocation_factor": factor,
                "allocated_volume": allocated,
            }
        )
        _allocate(engine, child, allocated, out)  # multi-level reconciliation


class ProductionAllocation:
    """The declared component. `run` is the whole contract."""

    def run(self, ctx: ComponentContext) -> ComponentResult:
        engine = ctx.open_engine()  # read-only; a component may not mutate sources
        root = ctx.job.entity_id
        if root is None:
            return ComponentResult(ctx.job.run_id, "failed", message="no acting entity")

        # The parent boundary's own volume for the day — the metered total.
        parent_obs = engine.get_latest_observation(root, _PARENT_TOTAL_OBS)
        parent_volume = float(parent_obs.value) if parent_obs and parent_obs.value else 0.0

        rows: list[dict] = []
        _allocate(engine, root, parent_volume, rows)

        writer = ctx.output(_OUTPUT_STORE)
        writer.write(rows)
        n = writer.commit()
        return ComponentResult(
            run_id=ctx.job.run_id,
            status="completed",
            output_store=_OUTPUT_STORE,
            rows_written=n,
        )
