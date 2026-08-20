"""End-to-end proof that the MCP server works via a real MCP session
(in-memory client/server transport) — the closest automated proxy to the
Phase 4 milestone ("can an AI client ask about wells in a field and get a
grounded answer") that doesn't need a live LLM.

Runs against the dedicated self-contained `demo` fixture (fixed sqlite data),
not the mutable cooper_basin example, so the assertions stay stable. See
tests/integration/_demo_project.py.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from _demo_project import MOOMBA_WELL_NAMES, TYPE_NAMES, WELL_TOTAL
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
async def test_get_entity_maps_identity_and_expr_transforms(demo_server) -> None:
    # _demo_project: well:1 = {name: "Moomba 12", uwi: "AU-MB012",
    # total_depth_ft: 8202.1, status_code: PRODN}
    async with Client(demo_server) as session:
        payload = await _call(session, "get_entity", {"type": "Well", "id": "well:1"})
        assert payload["identity"]["name"] == "Moomba 12"
        assert payload["identity"]["uwi"] == "AU-MB012"
        assert payload["identity"]["total_depth_m"] == pytest.approx(8202.1 * 0.3048)
        assert payload["identity"]["current_status"] == "production"


@pytest.mark.anyio
async def test_list_and_count_entities_agree(demo_server) -> None:
    async with Client(demo_server) as session:
        listed = await _call(session, "list_entities", {"type": "Well", "limit": 100})
        counted = await _call(session, "count_entities", {"type": "Well"})
        assert listed["total"] == WELL_TOTAL
        assert counted["count"] == WELL_TOTAL


@pytest.mark.anyio
async def test_get_relationships_field_resolves_real_row(demo_server) -> None:
    async with Client(demo_server) as session:
        payload = await _call(
            session, "get_relationships", {"entity_id": "well:1", "relationship": "field"}
        )
        assert len(payload["items"]) == 1
        assert payload["items"][0]["target"]["id"] == "field:1"
        assert payload["items"][0]["target"]["identity"]["name"] == "Moomba Field"


@pytest.mark.anyio
async def test_get_relationships_inbound_resolves_from_graph(demo_server) -> None:
    # inbound is graph-backed (demo_dir syncs the edge index).
    async with Client(demo_server) as session:
        payload = await _call(
            session, "get_relationships", {"entity_id": "field:1", "direction": "inbound"}
        )
        assert {it["target"]["identity"]["name"] for it in payload["items"]} == MOOMBA_WELL_NAMES


@pytest.mark.anyio
async def test_what_wells_are_in_moomba_field_workflow(demo_server) -> None:
    """Scripts the milestone question end-to-end through tool calls alone:
    "what wells are in the Moomba field and what's their status" — proving the
    tool surface alone is sufficient to answer it, no live LLM in the loop."""
    async with Client(demo_server) as session:
        fields = await _call(session, "list_entities", {"type": "Field"})
        moomba = next(f for f in fields["items"] if f["identity"]["name"] == "Moomba Field")

        wells = await _call(session, "list_entities", {"type": "Well", "limit": 100})
        matches = []
        for well in wells["items"]:
            rels = await _call(
                session, "get_relationships", {"entity_id": well["id"], "relationship": "field"}
            )
            if any(item["target"]["id"] == moomba["id"] for item in rels["items"]):
                matches.append(well)

        assert {w["identity"]["name"] for w in matches} == MOOMBA_WELL_NAMES
        assert all("current_status" in w["identity"] for w in matches)
