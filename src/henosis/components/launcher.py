"""Launchers: the one thing that varies across deployment tiers. A launcher
takes a serializable `ComponentJob`, runs the named component, and returns a
`ComponentResult`. Tier 0 (in-process) is wired here; the tier-1 subprocess
launcher and the tier-2 agent-job launcher slot in behind the same
`ComponentLauncher` interface without touching the contract or handlers.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from henosis.components.contract import ComponentContext, ComponentJob, ComponentResult
from henosis.components.registry import get_component

if TYPE_CHECKING:  # pragma: no cover - typing only
    from henosis.engine.engine import HenosisEngine


@runtime_checkable
class ComponentLauncher(Protocol):
    def launch(self, job: ComponentJob) -> ComponentResult: ...


class InProcessLauncher:
    """Tier 0: run the component in this process, handing it a read-only façade
    over the already-open serving engine. No isolation and no dependency
    freedom — right for dev and trivial components; tier 1 (subprocess + uv
    venv) is the isolating default and reuses this exact dispatch shape via a
    `henosis.component_runner` entry point."""

    def __init__(
        self,
        engine: HenosisEngine,
        project_dir: Path,
        *,
        output_root: Path | None = None,
    ) -> None:
        self._engine = engine
        self._project_dir = project_dir
        self._output_root = output_root

    def launch(self, job: ComponentJob) -> ComponentResult:
        component_cls = get_component(job.component)
        ctx = ComponentContext(
            job,
            self._project_dir,
            engine=self._engine,
            output_root=self._output_root,
        )
        return component_cls().run(ctx)


def _default_command(component: str) -> list[str]:
    """Run the runner under the current interpreter — process isolation (own
    DuckDB connection, own crash domain) without dependency isolation. Supply
    a `command_resolver` that returns a `uv run --project envs/<component> …`
    prefix to get the isolating tier-1 default (the component's own venv)."""
    return [sys.executable, "-m", "henosis.components.component_runner"]


class SubprocessLauncher:
    """Tier 1: run the component in a separate process, feeding it the job on
    stdin and reading the result on stdout. The subprocess constructs its own
    read-only engine from the compiled ontology store (no engine crosses the
    boundary), so a component gets full isolation — and, when `command_resolver`
    points at a per-component `uv` venv, full dependency freedom independent of
    the engine's own pins.

    `command_resolver(component) -> argv` returns the command that runs
    `henosis.components.component_runner`; the default runs the current
    interpreter. Resolution goes through entry points in that process, so the
    component must be installed there — the point of the isolating tier.
    """

    def __init__(
        self,
        project_dir: Path,
        *,
        command_resolver: Callable[[str], list[str]] = _default_command,
        output_root: Path | None = None,
        timeout: float | None = None,
    ) -> None:
        self._project_dir = project_dir
        self._command_resolver = command_resolver
        self._output_root = output_root
        self._timeout = timeout

    def launch(self, job: ComponentJob) -> ComponentResult:
        env = {
            "HENOSIS_PROJECT_DIR": str(self._project_dir),
            **(
                {"HENOSIS_COMPONENT_OUTPUT_ROOT": str(self._output_root)}
                if self._output_root
                else {}
            ),
        }
        import os

        proc = subprocess.run(
            self._command_resolver(job.component),
            input=json.dumps(job.to_json()),
            capture_output=True,
            text=True,
            env={**os.environ, **env},
            timeout=self._timeout,
        )
        if proc.returncode != 0 and not proc.stdout.strip():
            # The runner couldn't even emit a result (bad command, import error).
            return ComponentResult(
                run_id=job.run_id,
                status="failed",
                message=(proc.stderr or "component runner exited non-zero").strip()[:2000],
            )
        return ComponentResult(**json.loads(proc.stdout))
