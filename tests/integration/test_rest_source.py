"""T009 [US1]: list_entities fetches + materializes mapped fields from a REST
source, shape-identical to any other source (FR-003, AS-1.2, SC-001)."""

from __future__ import annotations

from pathlib import Path

from _rest_project import compile_dir, page_number_block, write_project
from _rest_server import rest_server

from henosis.engine.engine import HenosisEngine


def test_list_entities_materializes_mapped_rest_fields(tmp_path: Path) -> None:
    with rest_server(style="page_number", root="data", page_size=10) as (base_url, cfg):
        write_project(tmp_path, base_url, page_number_block(max_pages=10, page_size=10))
        compile_dir(tmp_path)
        with HenosisEngine(tmp_path) as eng:
            result = eng.list_entities("Well", limit=100)

    assert result.total == 25
    assert len(result.items) == 25
    first = next(e for e in result.items if e.id == "well:1")
    # id_prefix applied; mapped fields present with the shape any source yields.
    assert first.identity["name"] == "Well 1"
    assert first.identity["status"] == "active"


def test_get_entity_uses_item_endpoint(tmp_path: Path) -> None:
    with rest_server(style="page_number", root="data") as (base_url, cfg):
        write_project(tmp_path, base_url, page_number_block())
        compile_dir(tmp_path)
        cfg.request_count = 0
        with HenosisEngine(tmp_path) as eng:
            e = eng.get_entity("Well", "well:7")

    assert e.identity["name"] == "Well 7"
    # Only the item endpoint should have been hit (one GET), not the collection.
    assert cfg.request_count == 1


def test_list_entities_filter_applied_over_view(tmp_path: Path) -> None:
    with rest_server(style="page_number", root="data") as (base_url, _cfg):
        write_project(tmp_path, base_url, page_number_block())
        compile_dir(tmp_path)
        from henosis.engine.types import EntityFilters

        with HenosisEngine(tmp_path) as eng:
            active = eng.list_entities(
                "Well", filters=EntityFilters(properties={"identity.status": "active"}), limit=100
            )

    assert active.total == 13  # ids 1,3,5,...,25
    assert all(e.identity["status"] == "active" for e in active.items)
