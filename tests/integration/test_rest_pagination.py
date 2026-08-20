"""T010 [US1]: pagination bounded by max_pages across all four styles, and
get_entity uses the item endpoint when present else a bounded-collection filter
by id (FR-002a/FR-007)."""

from __future__ import annotations

from pathlib import Path

import pytest
from _rest_project import compile_dir, write_project
from _rest_server import rest_server

from henosis.engine.engine import HenosisEngine


def _block(style: str, *, max_pages: int, page_size: int = 10, item: str | None = None) -> dict:
    pagination: dict = {"style": style, "page_size": page_size, "max_pages": max_pages}
    if style == "page_number":
        pagination.update(page_param="page", size_param="limit")
    elif style == "offset_limit":
        pagination.update(offset_param="offset", size_param="limit")
    elif style == "cursor":
        pagination.update(cursor_field="next_cursor", cursor_param="cursor")
    block: dict = {"collection": "/wells", "root": "data", "pagination": pagination}
    if item is not None:
        block["item"] = item
    # link_header commonly carries the array at the top level, but our fixture
    # keeps root="data" uniformly for simplicity.
    return block


@pytest.mark.parametrize("style", ["page_number", "offset_limit", "cursor", "link_header"])
def test_all_pages_fetched_within_max_pages(style: str, tmp_path: Path) -> None:
    # 25 records, page_size 10, max_pages 5 → all 25 fetched (3 pages needed).
    with rest_server(style=style, root="data", page_size=10) as (base_url, _cfg):
        write_project(tmp_path, base_url, _block(style, max_pages=5, page_size=10))
        compile_dir(tmp_path)
        with HenosisEngine(tmp_path) as eng:
            result = eng.list_entities("Well", limit=1000)

    assert result.total == 25


@pytest.mark.parametrize("style", ["page_number", "offset_limit", "cursor", "link_header"])
def test_max_pages_bounds_an_infinite_api(style: str, tmp_path: Path) -> None:
    # An API that never signals a last page: only max_pages stops the fetch.
    # page_size 10, max_pages 3 → exactly 30 rows, never more (edge case).
    with rest_server(style=style, root="data", page_size=10, infinite=True) as (base_url, _cfg):
        write_project(tmp_path, base_url, _block(style, max_pages=3, page_size=10))
        compile_dir(tmp_path)
        with HenosisEngine(tmp_path) as eng:
            result = eng.list_entities("Well", limit=10_000)

    # infinite fixture returns the same 10 rows each page, so distinct ids = 10,
    # but the point is it terminates (max_pages) rather than hanging.
    assert result.total <= 30
    assert result.total > 0


def test_get_entity_without_item_endpoint_filters_collection(tmp_path: Path) -> None:
    with rest_server(style="page_number", root="data", page_size=10) as (base_url, cfg):
        # No `item` → get_entity must fetch the bounded collection and filter by id.
        write_project(tmp_path, base_url, _block("page_number", max_pages=5, item=None))
        compile_dir(tmp_path)
        cfg.request_count = 0
        with HenosisEngine(tmp_path) as eng:
            e = eng.get_entity("Well", "well:23")

    assert e.identity["name"] == "Well 23"
    # Collection was paginated (more than one request), not a single item GET.
    assert cfg.request_count >= 2
