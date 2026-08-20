"""`henosis graph` — report the graph store's node/edge counts (per
relationship), for inspecting what `henosis sync` materialised.
"""

from __future__ import annotations

from pathlib import Path
from typing import cast

import typer

from henosis.engine.engine import HenosisEngine


def graph_command(
    project: Path = typer.Option(
        Path("."), "--project", "-p", help="Project directory (containing henosis.yaml)"
    ),
) -> None:
    with HenosisEngine(project) as engine:
        rep = engine.graph_report()
    typer.echo(f"graph: {rep['nodes']} nodes, {rep['edges']} edges")
    by_relationship = cast("dict[str, int]", rep["edges_by_relationship"])
    for rel, n in by_relationship.items():
        typer.echo(f"  {rel}: {n}")
