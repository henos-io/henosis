"""`henosis compile` — validates a project (same checks as `henosis
validate`) and, only if it's valid, rebuilds the ontology tables in
`<project>/.henosis/ontology.duckdb`. Never writes anything on a failed
validation. See ontology/compiler.py.
"""

from __future__ import annotations

from pathlib import Path

import typer

from henosis.ontology.compiler import compile_project
from henosis.ontology.loader import (
    extract_actions,
    extract_project_and_entity_types,
    load_all_documents,
)
from henosis.ontology.store import default_ontology_path
from henosis.ontology.validator import validate_documents

_SEVERITY_COLOR = {
    "error": typer.colors.RED,
    "warning": typer.colors.YELLOW,
    "info": typer.colors.CYAN,
}


def compile_command(
    project: Path = typer.Option(
        Path("."), "--project", "-p", help="Project directory (containing henosis.yaml)"
    ),
) -> None:
    docs = load_all_documents(project)
    result = validate_documents(docs, project_dir=project)

    for issue in result.issues:
        color = _SEVERITY_COLOR.get(issue.severity, typer.colors.WHITE)
        typer.secho(f"[{issue.severity.upper()}] {issue.path}", fg=color, bold=True)
        typer.echo(f"  {issue.message}")
        typer.echo(f"  expected: {issue.expected}")
        typer.echo(f"  see: {issue.spec_ref}")

    if not result.ok:
        n_errors = len(result.errors)
        n_warnings = len(result.warnings)
        typer.secho(
            f"invalid: {n_errors} error(s), {n_warnings} warning(s) — not compiled",
            fg=typer.colors.RED,
        )
        raise typer.Exit(code=1)

    proj, entity_types = extract_project_and_entity_types(docs)
    actions = extract_actions(docs)
    assert proj is not None  # guaranteed by result.ok: a Project doc must have parsed

    ontology_path = default_ontology_path(project)
    compile_result = compile_project(proj, entity_types, ontology_path, actions)

    typer.secho(f"compiled {compile_result.ontology_path}", fg=typer.colors.GREEN, bold=True)
    typer.echo(f"  {compile_result.n_connections} connections")
    typer.echo(f"  {compile_result.n_entity_types} entity types")
    typer.echo(f"  {compile_result.n_properties} properties")
    typer.echo(f"  {compile_result.n_relationship_types} relationship types")
    typer.echo(f"  {compile_result.n_data_source_bindings} data source bindings")
