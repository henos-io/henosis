"""`henosis export --owl` — emit an RDF/OWL + SHACL interop view of the
compiled ontology taxonomy (classes, hierarchy, properties, ranges, enums,
cardinality, inverses, keys). See ontology/owl_export.py for the mapping.

rdflib is an optional dependency (the `owl` extra) so a normal install stays
lean — it is imported lazily here with an install hint if absent.
"""

from __future__ import annotations

from pathlib import Path

import typer


def export_command(
    owl: bool = typer.Option(
        False, "--owl", help="Emit the RDF/OWL + SHACL taxonomy view (the only format today)."
    ),
    project: Path = typer.Option(
        Path("."), "--project", "-p", help="Project directory (containing henosis.yaml)"
    ),
    out: Path | None = typer.Option(
        None,
        "--out",
        "-o",
        help="Directory to write <name>.ontology.ttl + <name>.shapes.ttl into; "
        "omit to print the ontology graph to stdout.",
    ),
    base_iri: str | None = typer.Option(
        None, "--base", help="Base IRI for project classes (default https://henosis.dev/o/<name>#)."
    ),
) -> None:
    if not owl:
        typer.secho(
            "specify a format: --owl (RDF/OWL + SHACL) is the only export today",
            fg=typer.colors.RED,
        )
        raise typer.Exit(code=2)

    try:
        from henosis.ontology.owl_export import export_project
    except ImportError:
        typer.secho(
            "OWL export needs rdflib — install the optional extra:\n"
            "  pip install 'henosis-engine[owl]'   (or: uv sync --extra owl)",
            fg=typer.colors.RED,
        )
        raise typer.Exit(code=1) from None

    try:
        ontology_ttl, shapes_ttl = export_project(project, base_iri=base_iri)
    except (ValueError, OSError) as e:
        typer.secho(f"export failed: {e}", fg=typer.colors.RED)
        raise typer.Exit(code=1) from e

    if out is None:
        typer.echo(ontology_ttl)
        return

    out.mkdir(parents=True, exist_ok=True)
    # Project name drives the filenames — read it back off the manifest dir name
    # is unreliable, so re-resolve via the loader is overkill; use the out stem.
    name = _project_name(project)
    onto_path = out / f"{name}.ontology.ttl"
    shapes_path = out / f"{name}.shapes.ttl"
    onto_path.write_text(ontology_ttl, encoding="utf-8")
    shapes_path.write_text(shapes_ttl, encoding="utf-8")
    typer.secho(f"wrote {onto_path}", fg=typer.colors.GREEN)
    typer.secho(f"wrote {shapes_path}", fg=typer.colors.GREEN)


def _project_name(project_dir: Path) -> str:
    """Best-effort project name for output filenames, falling back to the
    directory name if the manifest can't be read."""
    from henosis.ontology.loader import load_project_manifest
    from henosis.ontology.models import Project

    try:
        doc = load_project_manifest(project_dir)
    except Exception:
        return project_dir.resolve().name
    if isinstance(doc.document, Project):
        return doc.document.name
    return project_dir.resolve().name
