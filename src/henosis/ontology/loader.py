"""Discovers and parses henosis YAML files into Project / EntityType / Entity models.

Document-type dispatch: a raw YAML mapping's `type:` value is either the
literal "Project", the literal "EntityType", or (anything else) the name of
an EntityType that a hand-authored Entity instance belongs to. Which
EntityType names are actually *declared* is a cross-document question,
resolved in validator.py, not here.
"""

from __future__ import annotations

import glob
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pydantic
import yaml

from henosis.ontology.models import Action, Entity, EntityType, Project

PROJECT_MANIFEST_FILENAME = "henosis.yaml"

Document = Project | EntityType | Entity | Action


class LoaderError(Exception):
    """Raised for structural problems the parser can't recover from
    (missing manifest, a document with no `type:` key, a YAML syntax error).
    Distinct from a pydantic.ValidationError, which validator.py catches and
    converts into a ValidationIssue alongside everything else.
    """


@dataclass(frozen=True)
class ParsedDocument:
    """One parsed (or failed-to-parse) document, tagged with where it came from."""

    source_path: Path
    doc_index: int  # 0-based position among `---`-separated docs in the file
    document: Document | None  # None if parsing failed
    error: pydantic.ValidationError | None = None


def _read_yaml_documents(path: Path) -> list[dict[str, Any]]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        raise LoaderError(f"{path}: could not read file: {e}") from e
    try:
        raw_docs = list(yaml.safe_load_all(text))
    except yaml.YAMLError as e:
        raise LoaderError(f"{path}: invalid YAML: {e}") from e
    return [d for d in raw_docs if d is not None]


def parse_document(raw: dict[str, Any], *, source_path: Path, doc_index: int) -> ParsedDocument:
    doc_type = raw.get("type")
    if doc_type is None:
        raise LoaderError(f"{source_path} (document {doc_index}): missing required `type` key")

    model_cls: type[Document]
    if doc_type == "Project":
        model_cls = Project
    elif doc_type == "EntityType":
        model_cls = EntityType
    elif doc_type == "Action":
        model_cls = Action
    else:
        model_cls = Entity

    try:
        model = model_cls.model_validate(raw)
    except pydantic.ValidationError as e:
        return ParsedDocument(source_path=source_path, doc_index=doc_index, document=None, error=e)
    return ParsedDocument(source_path=source_path, doc_index=doc_index, document=model)


def load_documents_from_file(path: Path) -> list[ParsedDocument]:
    return [
        parse_document(raw, source_path=path, doc_index=i)
        for i, raw in enumerate(_read_yaml_documents(path))
    ]


def load_project_manifest(project_dir: Path) -> ParsedDocument:
    """Loads and parses just the Project manifest (henosis.yaml), without
    discovering model_files or instances.files yet — those globs are
    resolved relative to the manifest's own directory, which we only know
    once the manifest itself is parsed.
    """
    manifest_path = project_dir / PROJECT_MANIFEST_FILENAME
    if not manifest_path.is_file():
        raise LoaderError(f"{project_dir}: no {PROJECT_MANIFEST_FILENAME} found")
    docs = load_documents_from_file(manifest_path)
    if len(docs) != 1:
        raise LoaderError(
            f"{manifest_path}: expected exactly one document (the Project manifest), "
            f"found {len(docs)}"
        )
    return docs[0]


def discover_files(project_dir: Path, patterns: list[str]) -> list[Path]:
    """Resolves a list of globs (relative to project_dir) into a sorted,
    deduplicated list of existing file paths.
    """
    found: set[Path] = set()
    for pattern in patterns:
        matches = glob.glob(str(project_dir / pattern), recursive=True)
        found.update(Path(m) for m in matches)
    return sorted(found)


def load_all_documents(project_dir: Path) -> list[ParsedDocument]:
    """Loads the Project manifest, every EntityType/Entity document reachable
    via `ontology.model_files`, and every Entity document reachable via
    `instances.files`. Returns every document found — including ones that
    failed to parse — so validator.py can report every problem in one pass
    rather than stopping at the first bad file.
    """
    project_dir = Path(project_dir)
    manifest_doc = load_project_manifest(project_dir)
    all_docs = [manifest_doc]

    if isinstance(manifest_doc.document, Project):
        project = manifest_doc.document
        model_files = discover_files(project_dir, project.ontology.model_files)
        instance_files = discover_files(project_dir, project.instances.files)
        for path in model_files + instance_files:
            all_docs.extend(load_documents_from_file(path))

    return all_docs


def extract_project_and_entity_types(
    docs: list[ParsedDocument],
) -> tuple[Project | None, dict[str, EntityType]]:
    """Pulls the single Project and the {name: EntityType} map out of an
    already-loaded document list. Does not validate anything — callers
    (e.g. cmd_compile.py) must confirm ValidationResult.ok first; this just
    extracts what validate_documents() already resolved internally, for a
    downstream consumer like compiler.py that needs the typed objects
    rather than a validation report.
    """
    project = next((d.document for d in docs if isinstance(d.document, Project)), None)
    entity_types = {
        d.document.name: d.document for d in docs if isinstance(d.document, EntityType)
    }
    return project, entity_types


def extract_actions(docs: list[ParsedDocument]) -> list[Action]:
    """Pulls top-level `Action` resources out of an already-loaded document
    list (entity-scoped actions live under their EntityType and aren't here)."""
    return [d.document for d in docs if isinstance(d.document, Action)]
