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
async def test_registers_the_agent_tools(project_dir: Path) -> None:
    server = create_server(project_dir)
    tools = await server.list_tools()
    assert {t.name for t in tools} == {
        "list_types",
        "get_type",
        "find",
        "aggregate",
        "traverse",
        "observations",
        "get_document",
        "actions",
        "perform_action",
    }


@pytest.mark.anyio
async def test_only_perform_action_is_not_read_only(project_dir: Path) -> None:
    server = create_server(project_dir)
    tools = {t.name: t for t in await server.list_tools()}
    writes = {n for n, t in tools.items() if not (t.annotations and t.annotations.read_only_hint)}
    assert writes == {"perform_action"}


@pytest.mark.anyio
async def test_find_by_name_end_to_end_via_real_session(project_dir: Path) -> None:
    server = create_server(project_dir)
    async with Client(server) as session:
        result = await session.call_tool("find", {"names": ["Well A"]})
        assert result.is_error is False
        payload = json.loads(result.content[0].text)
        assert [(i["id"], i["name"]) for i in payload["items"]] == [("well:1", "Well A")]


@pytest.mark.anyio
async def test_error_case_returns_structured_dict_not_crash(project_dir: Path) -> None:
    server = create_server(project_dir)
    async with Client(server) as session:
        result = await session.call_tool("get_type", {"name": "NoSuchType"})
        assert result.is_error is False  # MCP reports errors in the payload, not as tool errors
        assert json.loads(result.content[0].text)["error"] == "TypeNotFound"
        missing = await session.call_tool("find", {"names": ["No Such Well"]})
        assert json.loads(missing.content[0].text)["error"] == "EntityNotFound"


@pytest.mark.anyio
async def test_lifespan_provides_a_working_engine_across_multiple_calls(
    project_dir: Path,
) -> None:
    server = create_server(project_dir)
    async with Client(server) as session:
        r1 = await session.call_tool("list_types", {})
        r2 = await session.call_tool(
            "find", {"expression": "entity.type == 'Well'", "count_only": True}
        )
        assert json.loads(r1.content[0].text)["types"]
        assert json.loads(r2.content[0].text)["count"] == 2
