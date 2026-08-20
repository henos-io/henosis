from __future__ import annotations

from henosis.ontology.models import EntityType
from henosis.ontology.schema_gen import generate_all_schemas, generate_schema


def test_generate_all_schemas_smoke() -> None:
    schemas = generate_all_schemas()
    assert set(schemas) == {"Project", "EntityType", "Entity"}
    for name, schema in schemas.items():
        assert schema["title"] == name
        assert "properties" in schema


def test_generate_schema_single_model() -> None:
    schema = generate_schema(EntityType)
    assert schema["title"] == "EntityType"
    assert "$defs" in schema  # union types produce nested $defs
