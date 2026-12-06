from __future__ import annotations

import json
from pathlib import Path

import pytest
from mcp import Client

from henosis.serving.mcp.server import create_server


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_registers_the_generic_data_tools(project_dir: Path) -> None:
    server = create_server(project_dir)
    tools = await server.list_tools()
    # The full query surface plus `perform_action` (dispatches a declared
    # action; henosis stores nothing itself). Deliberately excluded:
    # list_connections/test_connection (ops), network_graph (REST-only widget
    # surface), sync/graph_report (admin).
    assert {t.name for t in tools} == {
        "get_entity",
        "list_entities",
        "count_entities",
        "search_entities",
        "select",
        "aggregate",
        "get_facet_values",
        "list_types",
        "get_type",
        "get_relationships",
        "traverse",
        "impact",
        "get_observations",
        "get_latest_observation",
        "get_entity_history",
        "get_document",
        "list_actions",
        "perform_action",
        "list_action_requests",
    }


@pytest.mark.anyio
async def test_all_tools_marked_read_only(project_dir: Path) -> None:
    server = create_server(project_dir)
    tools = await server.list_tools()
    assert all(t.annotations is not None and t.annotations.read_only_hint for t in tools)


@pytest.mark.anyio
async def test_get_entity_end_to_end_via_real_session(project_dir: Path) -> None:
    server = create_server(project_dir)
    async with Client(server) as session:
        result = await session.call_tool("get_entity", {"type": "Well", "id": "well:1"})
        assert result.is_error is False
        payload = json.loads(result.content[0].text)
        assert payload["identity"]["name"] == "Well A"


@pytest.mark.anyio
async def test_error_case_returns_structured_dict_not_crash(project_dir: Path) -> None:
    server = create_server(project_dir)
    async with Client(server) as session:
        result = await session.call_tool("get_entity", {"type": "NoSuchType", "id": "x:1"})
        assert result.is_error is False  # accepted tradeoff — see Phase 4 plan
        payload = json.loads(result.content[0].text)
        assert payload["error"] == "TypeNotFound"


@pytest.mark.anyio
async def test_lifespan_provides_a_working_engine_across_multiple_calls(
    project_dir: Path,
) -> None:
    server = create_server(project_dir)
    async with Client(server) as session:
        r1 = await session.call_tool("list_types", {})
        r2 = await session.call_tool("count_entities", {"type": "Well"})
        assert json.loads(r1.content[0].text)["types"]
        assert json.loads(r2.content[0].text) == {"count": 2}
