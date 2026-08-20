"""Generates JSON Schema for the three resource types.

This is a thin wrapper around Pydantic v2's own `model_json_schema()` — not
a second validation engine. Actual validation happens via
`Model.model_validate()` in loader.py/models.py, which is both stricter and
gives better error locations than round-tripping through a generic
`jsonschema.validate()` pass over a schema derived from the same models.
The output here is a documentation/tooling artifact (e.g. for editor YAML
schema association), not something henosis validates against at runtime.
"""

from __future__ import annotations

from henosis.ontology.models import Entity, EntityType, Project


def generate_schema(model: type[Project] | type[EntityType] | type[Entity]) -> dict:
    return model.model_json_schema()


def generate_all_schemas() -> dict[str, dict]:
    return {
        "Project": generate_schema(Project),
        "EntityType": generate_schema(EntityType),
        "Entity": generate_schema(Entity),
    }
