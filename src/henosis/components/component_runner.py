"""Tier-1/2 worker entry point: `python -m henosis.components.component_runner`.

Reads a `ComponentJob` as JSON on stdin, reconstructs the `ComponentContext`
locally (the context constructs its *own* read-only engine from the compiled
ontology store), runs the component, and writes a `ComponentResult` as JSON on
stdout. This is exactly what `InProcessLauncher` does — same context, same
handler — only in a separate process/venv/container. That identity is why an
isolation tier is a launcher swap, not a code change.

The project directory comes from `HENOSIS_PROJECT_DIR`; an optional
`HENOSIS_COMPONENT_OUTPUT_ROOT` overrides where owned stores are written.
Because component resolution here goes through the `henosis.components`
entry-point group, the component must be installed in this process's
environment (the whole point of tier 1 — its own dependency set).
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from henosis.components.contract import ComponentContext, ComponentJob, ComponentResult
from henosis.components.registry import get_component


def run_job(job: ComponentJob, project_dir: Path, output_root: Path | None) -> ComponentResult:
    ctx = ComponentContext(job, project_dir, output_root=output_root)
    try:
        return get_component(job.component)().run(ctx)
    finally:
        ctx.close()


def main(argv: list[str] | None = None) -> int:
    raw = sys.stdin.read()
    job = ComponentJob.from_json(json.loads(raw))
    project_dir = Path(os.environ["HENOSIS_PROJECT_DIR"])
    root_env = os.environ.get("HENOSIS_COMPONENT_OUTPUT_ROOT")
    output_root = Path(root_env) if root_env else None

    try:
        result = run_job(job, project_dir, output_root)
    except Exception as exc:  # a component/engine failure → a failed result, not a crash
        result = ComponentResult(run_id=job.run_id, status="failed", message=repr(exc))

    sys.stdout.write(json.dumps(result.to_json()))
    sys.stdout.flush()
    return 0 if result.status != "failed" else 1


if __name__ == "__main__":  # pragma: no cover - process entry point
    raise SystemExit(main())
