"""T024 — the `format` param is non-breaking and shape-aware.

Placed alongside the other MCP handler tests so it reuses the `engine` fixture
(tests/unit/serving/mcp/conftest.py). Covers: each of the 7 row-shaped tools
with no `format` arg is byte-identical to an explicit `format="json"` call and
carries no tabular keys; a successful list under `format="tsv"` becomes a table;
and a nested/single result (`get_entity`, a graph result) falls back to JSON
with a `format_note`.
"""

from __future__ import annotations

from henosis.engine.engine import HenosisEngine
from henosis.serving.mcp import formats, handlers


def _row_shaped_calls(engine: HenosisEngine):
    """(name, default_result, json_result) for each of the 7 row-shaped tools."""
    return [
        (
            "list_entities",
            handlers.list_entities(engine, "Well"),
            handlers.list_entities(engine, "Well", format="json"),
        ),
        (
            "select",
            handlers.select(engine, "entity.type == 'Well'"),
            handlers.select(engine, "entity.type == 'Well'", format="json"),
        ),
        (
            "search_entities",
            handlers.search_entities(engine, "Well", types=["Well"]),
            handlers.search_entities(engine, "Well", types=["Well"], format="json"),
        ),
        (
            "get_facet_values",
            handlers.get_facet_values(engine, "Well", "state.status"),
            handlers.get_facet_values(engine, "Well", "state.status", format="json"),
        ),
        (
            "get_relationships",
            handlers.get_relationships(engine, "well:1"),
            handlers.get_relationships(engine, "well:1", format="json"),
        ),
        (
            "get_entity_history",
            handlers.get_entity_history(
                engine, "Well", "well:1", "yearly", "2020-01-01", "2021-06-01"
            ),
            handlers.get_entity_history(
                engine, "Well", "well:1", "yearly", "2020-01-01", "2021-06-01", format="json"
            ),
        ),
        (
            "get_observations",
            handlers.get_observations(engine, "well:1", "water_cut", "2020-01-01", "2021-06-01"),
            handlers.get_observations(
                engine, "well:1", "water_cut", "2020-01-01", "2021-06-01", format="json"
            ),
        ),
    ]


def test_no_format_is_byte_identical_to_json(engine: HenosisEngine) -> None:
    for name, default_result, json_result in _row_shaped_calls(engine):
        assert default_result == json_result, name
        # No tabular keys leak into the default JSON shape.
        if "error" not in default_result:
            assert "format" not in default_result, name
            assert "rows" not in default_result, name


def test_tsv_transforms_a_successful_list(engine: HenosisEngine) -> None:
    out = handlers.list_entities(engine, "Well", format="tsv")
    assert out.get("format") == "tsv"
    assert "columns" in out and "rows" in out
    assert "id" in out["columns"]
    # The scalar envelope survives.
    assert "total" in out


def test_nested_single_result_falls_back_to_json(engine: HenosisEngine) -> None:
    # get_entity is a single entity (no row list): tsv is inapplicable.
    entity = handlers.get_entity(engine, "Well", "well:1")
    fell_back = formats.apply_format(entity, "tsv")
    assert "format_note" in fell_back
    assert "rows" not in fell_back
    # The original fields are all still present unchanged.
    for k, v in entity.items():
        assert fell_back[k] == v


def test_graph_result_two_lists_falls_back(engine: HenosisEngine) -> None:
    # A nodes+edges graph result has two lists ⇒ not a homogeneous list ⇒ JSON.
    graph = {"nodes": [{"id": "a"}], "edges": [{"src": "a", "dst": "a"}], "origin": "a"}
    out = formats.apply_format(graph, "tsv")
    assert "format_note" in out
    assert out["nodes"] == graph["nodes"]
    assert out["edges"] == graph["edges"]
