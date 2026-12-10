"""End-to-end proof that the MCP server works via a real MCP session
(in-memory client/server transport) — the closest automated proxy to the
Phase 4 milestone ("can an AI client ask about wells in a field and get a
grounded answer") that doesn't need a live LLM.

Runs against the dedicated self-contained `demo` fixture (fixed sqlite data),
not the mutable oil_gas example, so the assertions stay stable. See
tests/integration/_demo_project.py.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from _demo_project import ARLEN_WELL_NAMES, TYPE_NAMES, WELL_TOTAL
from mcp import Client

from henosis.serving.mcp.server import create_server


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def demo_server(demo_dir: Path):
    return create_server(demo_dir)


async def _call(session, name: str, arguments: dict) -> dict:
    result = await session.call_tool(name, arguments)
    return json.loads(result.content[0].text)


@pytest.mark.anyio
async def test_list_types_matches_fixture(demo_server) -> None:
    async with Client(demo_server) as session:
        payload = await _call(session, "list_types", {})
        assert {t["name"] for t in payload["types"]} == TYPE_NAMES


@pytest.mark.anyio
async def test_get_type_well_matches_compiled_ontology(demo_server) -> None:
    async with Client(demo_server) as session:
        payload = await _call(session, "get_type", {"name": "Well"})
        assert payload["has_data_source"] is True
        assert {p["name"] for p in payload["identity"]} >= {
            "name",
            "uwi",
            "total_depth_m",
            "current_status",
        }
        assert {r["name"] for r in payload["relationships"]} == {"field", "operator"}


@pytest.mark.anyio
async def test_find_by_name_maps_identity_and_expr_transforms(demo_server) -> None:
    # _demo_project: well:1 = {name: "Arlen 12", uwi: "DEMO-AR012",
    # total_depth_ft: 8202.1, status_code: PRODN}
    async with Client(demo_server) as session:
        payload = await _call(
            session,
            "find",
            {
                "names": ["Arlen 12"],
                "fields": ["uwi", "total_depth_m", "current_status"],
            },
        )
        (well,) = payload["items"]
        assert well["id"] == "well:1"
        assert well["uwi"] == "DEMO-AR012"
        assert well["total_depth_m"] == pytest.approx(8202.1 * 0.3048)
        assert well["current_status"] == "production"


@pytest.mark.anyio
async def test_find_rows_and_count_agree(demo_server) -> None:
    async with Client(demo_server) as session:
        listed = await _call(session, "find", {"expression": "entity.type == 'Well'", "limit": 100})
        counted = await _call(
            session, "find", {"expression": "entity.type == 'Well'", "count_only": True}
        )
        assert len(listed["items"]) == WELL_TOTAL
        assert counted["count"] == WELL_TOTAL


@pytest.mark.anyio
async def test_relationship_shorthand_resolves_real_row(demo_server) -> None:
    async with Client(demo_server) as session:
        payload = await _call(
            session,
            "find",
            {"names": ["Arlen 12"], "project": {"field": "entity.field"}},
        )
        assert payload["items"][0]["field"] == ["field:1"]


@pytest.mark.anyio
async def test_inbound_relationship_resolves_from_graph(demo_server) -> None:
    # inbound is graph-backed (demo_dir syncs the edge index).
    async with Client(demo_server) as session:
        payload = await _call(
            session,
            "find",
            {
                "names": ["Arlen Field"],
                "project": {"wells": "related(entity,'field','inbound')"},
            },
        )
        wells = payload["items"][0]["wells"]
        named = await _call(session, "find", {"names": wells})
        assert {i["name"] for i in named["items"]} == ARLEN_WELL_NAMES


@pytest.mark.anyio
async def test_what_wells_are_in_arlen_field_workflow(demo_server) -> None:
    """The milestone question in one tool call: "what wells are in the Arlen
    field and what's their status" — no live LLM in the loop."""
    async with Client(demo_server) as session:
        wells = await _call(
            session,
            "find",
            {
                "expression": "entity.type == 'Well' && 'field:1' in entity.field",
                "fields": ["current_status"],
            },
        )
        assert {w["name"] for w in wells["items"]} == ARLEN_WELL_NAMES
        assert all("current_status" in w for w in wells["items"])
