from __future__ import annotations

from typing import Any

from henosis.engine import mapper
from henosis.ontology.store import PrimaryBinding


def _binding(**overrides: Any) -> PrimaryBinding:
    base: dict[str, Any] = dict(
        entity_type_name="Well",
        extends=None,
        abstract=False,
        source_table="wells",
        id_column="id",
        id_prefix="well:",
        column_mapping={},
        relationship_mapping={},
        connection_name="db",
        connection_type="sqlite",
        config={},
        valid_from_column=None,
        valid_to_column=None,
    )
    base.update(overrides)
    return PrimaryBinding(**base)


def test_row_to_entity_splits_dotted_aliases() -> None:
    binding = _binding()
    columns = ["__id__", "identity.name", "state.status"]
    row = (1, "Well A", "active")
    entity = mapper.row_to_entity(binding, columns, row)
    assert entity.type == "Well"
    assert entity.id == "well:1"
    assert entity.identity == {"name": "Well A"}
    assert entity.state == {"status": "active"}
    assert entity.spatial is None


def test_row_to_entity_includes_spatial_only_when_present() -> None:
    binding = _binding()
    columns = ["__id__", "identity.name", "spatial.geometry"]
    row = (1, "Well A", "POINT(1 2)")
    entity = mapper.row_to_entity(binding, columns, row)
    assert entity.spatial == {"geometry": "POINT(1 2)"}


def test_row_to_entity_empty_identity_and_state_when_only_id_selected() -> None:
    binding = _binding()
    entity = mapper.row_to_entity(binding, ["__id__"], (42,))
    assert entity.identity == {}
    assert entity.state == {}
    assert entity.spatial is None


def test_rows_to_entities_maps_each_row() -> None:
    binding = _binding()
    columns = ["__id__", "identity.name"]
    rows = [(1, "Well A"), (2, "Well B")]
    entities = mapper.rows_to_entities(binding, columns, rows)
    assert [e.id for e in entities] == ["well:1", "well:2"]
    assert [e.identity["name"] for e in entities] == ["Well A", "Well B"]


def test_row_to_entity_uses_binding_id_prefix() -> None:
    binding = _binding(id_prefix="field:")
    entity = mapper.row_to_entity(binding, ["__id__"], (7,))
    assert entity.id == "field:7"
