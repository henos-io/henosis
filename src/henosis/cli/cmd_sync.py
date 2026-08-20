"""`henosis sync` — populate the graph store (`graph_nodes`/`graph_edges`)
from the compiled relationship bindings.
"""

from __future__ import annotations

from pathlib import Path

import typer

from henosis.cli.progress import phase
from henosis.engine.engine import HenosisEngine


def sync_command(
    project: Path = typer.Option(
        Path("."), "--project", "-p", help="Project directory (containing henosis.yaml)"
    ),
    max_rows: int | None = typer.Option(
        None,
        "--max-rows",
        help="Optional cap: SKIP any source table larger than this many rows "
        "(and query those relationships live) instead of streaming them. Default: "
        "unbounded — every relationship is streamed in bounded Arrow batches.",
    ),
) -> None:
    # One rewriting line rather than a line per binding: a sync over a wide
    # ontology emits hundreds, which buries the summary that follows.
    with phase("syncing the graph") as step:
        done = 0

        def _report(message: str) -> None:
            nonlocal done
            done += 1
            step.detail(f"{done} bindings — {message.strip().rstrip(' …')}")

        with HenosisEngine(project, read_only=False) as engine:
            report = engine.sync(max_rows=max_rows, progress=_report)
    typer.echo(f"synced {report.nodes} nodes, {report.edges} edges "
               f"across {len(report.synced)} relationship binding(s)")
    for et, rel, table, n in report.skipped:
        target = f"{et} (nodes + FK edges)" if rel == "*" else f"{et}.{rel}"
        typer.echo(
            f"  SKIPPED {target}: source {table} has {n:,} rows over the cap "
            f"— query it live instead of pre-materialising",
            err=True,
        )
    for et, rel, err in report.failed:
        typer.echo(f"  FAILED {et}.{rel}: {err}", err=True)
    if report.failed:
        raise typer.Exit(code=1)
