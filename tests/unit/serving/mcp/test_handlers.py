from __future__ import annotations

from henosis.engine.engine import HenosisEngine
from henosis.serving.mcp import handlers


def test_get_entity_success(engine: HenosisEngine) -> None:
    result = handlers.get_entity(engine, "Well", "well:1")
    assert result == {
        "type": "Well",
        "id": "well:1",
        "identity": {"name": "Well A"},
        "state": {"status": "shut-in"},
        "spatial": None,
    }


def test_search_entities_success(engine: HenosisEngine) -> None:
    result = handlers.search_entities(engine, "Well A", types=["Well"])
    assert "error" not in result
    assert {i["id"] for i in result["items"]} == {"well:1"}


def test_search_entities_unknown_type(engine: HenosisEngine) -> None:
    result = handlers.search_entities(engine, "x", types=["NoSuchType"])
    assert result["error"] == "TypeNotFound"


def test_select_success(engine: HenosisEngine) -> None:
    result = handlers.select(engine, "entity.type == 'Well' && entity.state.status == 'active'")
    assert "error" not in result
    assert {i["id"] for i in result["items"]} == {"well:2"}


def test_select_invalid_expression(engine: HenosisEngine) -> None:
    result = handlers.select(engine, "this is not (((valid")
    assert result["error"] == "SelectionError"


def test_select_plain_items_omit_computed(engine: HenosisEngine) -> None:
    # No projection → the null `computed` is dropped from the payload.
    result = handlers.select(engine, "entity.type == 'Well' && entity.state.status == 'active'")
    assert all("computed" not in i for i in result["items"])


def test_select_projection_and_ranking(engine: HenosisEngine) -> None:
    # Projection + descending order returned in one call. well:1 links field:1
    # (count 1); well:2 links none (count 0) → ranks last descending.
    result = handlers.select(
        engine,
        "entity.type == 'Well'",
        project={"fields": "size(related(entity,'field'))"},
        order_by="fields",
        descending=True,
    )
    assert "error" not in result
    assert [i["id"] for i in result["items"]] == ["well:1", "well:2"]
    assert result["items"][0]["computed"] == {"fields": 1}
    assert result["items"][1]["computed"] == {"fields": 0}


def test_get_entity_at_point_in_time(engine: HenosisEngine) -> None:
    result = handlers.get_entity(engine, "Well", "well:1", at="2020-06-01T00:00:00")
    assert result["state"] == {"status": "active"}


def test_get_entity_not_found(engine: HenosisEngine) -> None:
    result = handlers.get_entity(engine, "Well", "well:999")
    assert result == {"error": "EntityNotFound", "message": "no 'Well' entity with id 'well:999'"}


def test_get_entity_type_not_found(engine: HenosisEngine) -> None:
    result = handlers.get_entity(engine, "NoSuchType", "x:1")
    assert result["error"] == "TypeNotFound"


def test_get_entity_field_not_supported(engine: HenosisEngine) -> None:
    result = handlers.get_entity(engine, "Well", "well:1", fields=["observations.water_cut"])
    assert result["error"] == "FieldNotSupported"


def test_get_entity_field_not_found(engine: HenosisEngine) -> None:
    result = handlers.get_entity(engine, "Well", "well:1", fields=["identity.nonexistent"])
    assert result["error"] == "FieldNotFound"


def test_get_entity_bad_at_string_returns_value_error(engine: HenosisEngine) -> None:
    result = handlers.get_entity(engine, "Well", "well:1", at="not-a-date")
    assert result["error"] == "ValueError"


def test_list_entities_success(engine: HenosisEngine) -> None:
    result = handlers.list_entities(engine, "Well")
    assert result["total"] == 2
    assert {item["id"] for item in result["items"]} == {"well:1", "well:2"}
    assert result["limit"] == 50
    assert result["offset"] == 0


def test_list_entities_no_data_source_returns_empty(engine: HenosisEngine) -> None:
    result = handlers.list_entities(engine, "Basin")
    assert result == {"items": [], "total": 0, "limit": 50, "offset": 0}


def test_list_entities_with_filter(engine: HenosisEngine) -> None:
    result = handlers.list_entities(engine, "Well", filters={"state.status": "active"})
    assert [item["id"] for item in result["items"]] == ["well:2"]


def test_list_entities_bad_filter_operator_returns_value_error(engine: HenosisEngine) -> None:
    result = handlers.list_entities(engine, "Well", filters={"state.status": {"startswith": "a"}})
    assert result["error"] == "ValueError"


def test_count_entities(engine: HenosisEngine) -> None:
    assert handlers.count_entities(engine, "Well") == {"count": 2}


def test_count_entities_type_not_found(engine: HenosisEngine) -> None:
    result = handlers.count_entities(engine, "NoSuchType")
    assert result["error"] == "TypeNotFound"


def test_list_types(engine: HenosisEngine) -> None:
    result = handlers.list_types(engine)
    assert {t["name"] for t in result["types"]} == {"Well", "Field", "Basin"}


def test_get_type_well(engine: HenosisEngine) -> None:
    result = handlers.get_type(engine, "Well")
    assert result["has_data_source"] is True
    assert {r["name"] for r in result["relationships"]} == {"field", "basin"}


def test_get_type_not_found(engine: HenosisEngine) -> None:
    result = handlers.get_type(engine, "NoSuchType")
    assert result["error"] == "TypeNotFound"


def test_get_relationships_simple_fk(engine: HenosisEngine) -> None:
    result = handlers.get_relationships(engine, "well:1", relationship="field")
    assert result["entity_id"] == "well:1"
    assert len(result["items"]) == 1
    assert result["items"][0]["target"]["id"] == "field:1"


def test_get_relationships_unknown_relationship_field_not_found(engine: HenosisEngine) -> None:
    result = handlers.get_relationships(engine, "well:1", relationship="nonexistent")
    assert result["error"] == "FieldNotFound"


def test_get_relationships_no_binding_field_not_supported(engine: HenosisEngine) -> None:
    result = handlers.get_relationships(engine, "well:1", relationship="basin")
    assert result["error"] == "FieldNotSupported"


def test_get_relationships_inbound_unsynced_returns_empty(engine: HenosisEngine) -> None:
    # Inbound is graph-backed; unsynced it returns empty (no error), and the
    # freshness bound is null.
    result = handlers.get_relationships(engine, "well:1", direction="inbound")
    assert "error" not in result
    assert result["items"] == [] and result["synced_at"] is None


def test_get_relationships_type_not_found_for_unknown_prefix(engine: HenosisEngine) -> None:
    result = handlers.get_relationships(engine, "nosuch:1")
    assert result["error"] == "TypeNotFound"


def test_list_connections(engine: HenosisEngine) -> None:
    result = handlers.list_connections(engine)
    assert result["connections"] == [{"name": "db", "connection_type": "sqlite"}]


def test_test_connection_ok(engine: HenosisEngine) -> None:
    result = handlers.test_connection(engine, "db")
    assert result["ok"] is True


def test_test_connection_unknown_name(engine: HenosisEngine) -> None:
    result = handlers.test_connection(engine, "nonexistent")
    assert result["error"] == "ConnectionNotFound"
