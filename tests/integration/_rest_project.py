"""Helper: write a minimal henosis project whose single EntityType (`Well`)
is sourced from a `rest` connection, then compile it. Shared by the US1
REST-source integration tests.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from henosis.ontology import store
from henosis.ontology.compiler import compile_project
from henosis.ontology.loader import extract_project_and_entity_types, load_all_documents
from henosis.ontology.validator import ValidationResult, validate_documents


def write_project(
    project_dir: Path,
    base_url: str,
    rest_block: dict[str, Any],
    *,
    auth: str = "none",
    columns: dict[str, str] | None = None,
    connection_extra: dict[str, Any] | None = None,
) -> None:
    """Write henosis.yaml + models/well.yaml for a rest-sourced `Well`."""
    (project_dir / "models").mkdir(parents=True, exist_ok=True)

    connection: dict[str, Any] = {"type": "rest", "url": base_url, "auth": auth}
    connection.update(connection_extra or {})
    project = {
        "type": "Project",
        "name": "rest_demo",
        "version": "0.1.0",
        "connections": {"api": connection},
        "ontology": {"model_files": ["models/*.yaml"]},
    }
    (project_dir / "henosis.yaml").write_text(yaml.safe_dump(project, sort_keys=False))

    well = {
        "type": "EntityType",
        "name": "Well",
        "extends": "PhysicalAsset",
        "identity": {
            "name": {"type": "string", "required": True},
            "status": {"type": "string"},
        },
        "data_source": {
            "connection": "api",
            "rest": rest_block,
            "id_column": "id",
            "id_prefix": "well:",
            "columns": columns or {"identity.name": "name", "identity.status": "status"},
        },
    }
    (project_dir / "models" / "well.yaml").write_text(yaml.safe_dump(well, sort_keys=False))


def validate(project_dir: Path) -> ValidationResult:
    docs = load_all_documents(project_dir)
    return validate_documents(docs, project_dir=project_dir)


def compile_dir(project_dir: Path) -> None:
    docs = load_all_documents(project_dir)
    result = validate_documents(docs, project_dir=project_dir)
    assert result.ok, [f"{i.severity} {i.path}: {i.message}" for i in result.errors]
    project, entity_types = extract_project_and_entity_types(docs)
    assert project is not None
    compile_project(project, entity_types, store.default_ontology_path(project_dir))


def page_number_block(max_pages: int = 10, page_size: int = 10) -> dict[str, Any]:
    return {
        "collection": "/wells",
        "item": "/wells/{raw_id}",
        "root": "data",
        "pagination": {
            "style": "page_number",
            "page_param": "page",
            "size_param": "limit",
            "page_size": page_size,
            "max_pages": max_pages,
        },
    }
