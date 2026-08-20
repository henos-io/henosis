"""`henosis validate` — validates a project directory against the v0.3
grammar: Pydantic structural checks, cross-document checks, and the
expr: DuckDB probe. See ontology/validator.py.
"""

from __future__ import annotations

from pathlib import Path

import typer

from henosis.ontology.validator import validate_project

_SEVERITY_COLOR = {
    "error": typer.colors.RED,
    "warning": typer.colors.YELLOW,
    "info": typer.colors.CYAN,
}


def validate_command(
    project: Path = typer.Option(
        Path("."), "--project", "-p", help="Project directory (containing henosis.yaml)"
    ),
) -> None:
    result = validate_project(project)

    for issue in result.issues:
        color = _SEVERITY_COLOR.get(issue.severity, typer.colors.WHITE)
        typer.secho(f"[{issue.severity.upper()}] {issue.path}", fg=color, bold=True)
        typer.echo(f"  {issue.message}")
        typer.echo(f"  expected: {issue.expected}")
        typer.echo(f"  see: {issue.spec_ref}")

    n_errors = len(result.errors)
    n_warnings = len(result.warnings)
    if result.ok:
        typer.secho(f"valid ({n_warnings} warning(s))", fg=typer.colors.GREEN)
    else:
        typer.secho(f"invalid: {n_errors} error(s), {n_warnings} warning(s)", fg=typer.colors.RED)
        raise typer.Exit(code=1)
