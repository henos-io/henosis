"""`henosis init` — scaffold a worked example and take it to runnable:
copy the template, seed its sources, compile, sync. The quickstart path for
an installed henosis, which has no checkout to `-p examples/…` at.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import typer

from henosis.cli.cmd_compile import compile_command
from henosis.cli.cmd_sync import sync_command
from henosis.cli.progress import phase
from henosis.scaffold import EXAMPLES, Example, TemplateNotFound, by_slug, scaffold

# Seed, compile, sync — the work `init` does after scaffolding. Scaffolding
# itself is instant and reports its own line, so it is not a numbered step.
_STEPS = 3


def _print_catalog() -> None:
    typer.secho("available examples", bold=True)
    for example in EXAMPLES:
        typer.secho(f"  {example.slug}", fg=typer.colors.CYAN, bold=True)
        typer.echo(f"    {example.title}")
        typer.echo(f"    {example.summary}")
    typer.echo()
    typer.echo("usage: henosis init <example> [destination]")


def _run_seed(example: Example, project_dir: Path) -> None:
    assert example.seed_script is not None
    # own_output: the seed script is a subprocess reporting its own phases.
    with phase(
        f"seeding — {example.seed_script} builds this example's stand-in source systems",
        index=1,
        total=_STEPS,
        own_output=True,
    ):
        # cwd = the project dir: seed scripts resolve fixtures and sibling
        # imports relative to themselves. Output is inherited so progress
        # shows live.
        completed = subprocess.run(  # noqa: S603 - fixed argv, no shell
            [sys.executable, example.seed_script],
            cwd=project_dir,
        )
    if completed.returncode != 0:
        typer.secho(
            f"seed failed (exit {completed.returncode}) — the project was scaffolded at "
            f"{project_dir} but has no data yet",
            fg=typer.colors.RED,
        )
        raise typer.Exit(code=1)


def _print_next_steps(example: Example, project_dir: Path, *, ready: bool) -> None:
    typer.echo()
    typer.secho("next:", bold=True)
    if ready:
        typer.echo(f"  henosis serve -p {project_dir} --mcp")
        typer.echo("  open http://127.0.0.1:8000   # explorer; MCP is mounted at /mcp")
    else:
        if example.seed_script:
            typer.echo(f"  python {project_dir / example.seed_script}")
        typer.echo(f"  henosis compile -p {project_dir}")
        typer.echo(f"  henosis sync -p {project_dir}")
        typer.echo(f"  henosis serve -p {project_dir} --mcp")
    for doc in example.docs:
        typer.echo(f"  see {project_dir / doc}")


def init_command(
    example: str = typer.Argument(
        None, help="Example to scaffold (omit to list what's available)"
    ),
    destination: Path = typer.Argument(
        None, help="Directory to create [default: ./<example>]"
    ),
    list_examples: bool = typer.Option(
        False, "--list", "-l", help="List the examples that can be scaffolded, then exit"
    ),
    force: bool = typer.Option(
        False, "--force", "-f", help="Scaffold into the destination even if it is not empty"
    ),
    seed: bool = typer.Option(
        True,
        "--seed/--no-seed",
        help="Run the example's seed script to generate its source systems. "
        "--no-seed also skips compile and sync, which need that data to exist.",
    ),
    compile_project: bool = typer.Option(
        True, "--compile/--no-compile", help="Compile the ontology store after seeding"
    ),
    sync_graph: bool = typer.Option(
        True, "--sync/--no-sync", help="Populate the graph store after compiling"
    ),
) -> None:
    if list_examples or example is None:
        _print_catalog()
        raise typer.Exit(code=0)

    chosen = by_slug(example)
    if chosen is None:
        known = ", ".join(e.slug for e in EXAMPLES)
        typer.secho(f"unknown example '{example}' — known examples: {known}", fg=typer.colors.RED)
        raise typer.Exit(code=1)

    project_dir = (destination or Path(chosen.slug)).resolve()

    try:
        result = scaffold(chosen, project_dir, force=force)
    except (FileExistsError, NotADirectoryError, TemplateNotFound) as exc:
        typer.secho(str(exc), fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc

    typer.secho(f"scaffolded {chosen.slug} into {project_dir}", fg=typer.colors.GREEN, bold=True)
    typer.echo(f"  {len(result.files)} files")

    if not seed or chosen.seed_script is None:
        _print_next_steps(chosen, project_dir, ready=False)
        return

    _run_seed(chosen, project_dir)

    if not compile_project:
        _print_next_steps(chosen, project_dir, ready=False)
        return
    with phase("compiling the ontology", index=2, total=_STEPS, own_output=True):
        compile_command(project=project_dir)

    if not sync_graph:
        _print_next_steps(chosen, project_dir, ready=False)
        return
    with phase("building the graph index", index=3, total=_STEPS, own_output=True):
        sync_command(project=project_dir, max_rows=None)

    _print_next_steps(chosen, project_dir, ready=True)
