from __future__ import annotations

from pathlib import Path

import pytest

from henosis.ontology.loader import (
    LoaderError,
    load_all_documents,
    load_project_manifest,
    parse_document,
)
from henosis.ontology.models import Entity, EntityType, Project


def test_load_all_documents_sample_project(sample_project_dir: Path) -> None:
    docs = load_all_documents(sample_project_dir)

    # 1 Project manifest + 3 EntityType (field/well/maintenance_event) + 2 Entity (fields)
    assert len(docs) == 6
    assert all(d.error is None for d in docs), [d.error for d in docs if d.error]

    by_type = {}
    for d in docs:
        by_type.setdefault(type(d.document).__name__, []).append(d.document)
    assert len(by_type["Project"]) == 1
    assert len(by_type["EntityType"]) == 3
    assert len(by_type["Entity"]) == 2
    assert {et.name for et in by_type["EntityType"]} == {"Field", "Well", "MaintenanceEvent"}


def test_load_project_manifest_missing_file(tmp_path: Path) -> None:
    with pytest.raises(LoaderError, match="no henosis.yaml"):
        load_project_manifest(tmp_path)


def test_parse_document_missing_type_key(tmp_path: Path) -> None:
    with pytest.raises(LoaderError, match="missing required `type` key"):
        parse_document({"name": "oops"}, source_path=tmp_path / "x.yaml", doc_index=0)


def test_parse_document_dispatches_on_type_value(tmp_path: Path) -> None:
    project_doc = parse_document(
        {"type": "Project", "name": "p", "version": "0.1.0"}, source_path=tmp_path, doc_index=0
    )
    assert isinstance(project_doc.document, Project)

    et_doc = parse_document(
        {"type": "EntityType", "name": "Well", "extends": "PhysicalAsset"},
        source_path=tmp_path,
        doc_index=0,
    )
    assert isinstance(et_doc.document, EntityType)

    entity_doc = parse_document(
        {"type": "Well", "id": "well:1", "identity": {}}, source_path=tmp_path, doc_index=0
    )
    assert isinstance(entity_doc.document, Entity)
    assert entity_doc.document.type == "Well"


def test_parse_document_captures_pydantic_error_instead_of_raising(tmp_path: Path) -> None:
    doc = parse_document(
        {"type": "EntityType", "name": "not-pascal-case", "extends": "PhysicalAsset"},
        source_path=tmp_path,
        doc_index=0,
    )
    assert doc.document is None
    assert doc.error is not None


def test_invalid_yaml_raises_loader_error(tmp_path: Path) -> None:
    bad_file = tmp_path / "bad.yaml"
    bad_file.write_text("type: [unterminated", encoding="utf-8")
    from henosis.ontology.loader import load_documents_from_file

    with pytest.raises(LoaderError, match="invalid YAML"):
        load_documents_from_file(bad_file)
