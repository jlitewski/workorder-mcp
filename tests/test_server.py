from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import TextContent

from workorder_mcp.config import Settings
from workorder_mcp.server import _tool_errors, create_server

TOOL_NAMES = {
    "createGroup",
    "getGroupBrief",
    "getGroupDesc",
    "listGroups",
    "createWorkorder",
    "getWorkorder",
    "listWorkorders",
    "updateWorkorder",
    "getWorkorderHistory",
    "addObservation",
    "updateObservation",
    "listObservations",
}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        project_root=tmp_path,
        db_path=tmp_path / ".agents" / "workorders.sqlite",
    )


@pytest.fixture
def server(settings: Settings):
    return create_server(settings)


@pytest.fixture
async def client(server):
    async with Client(server) as connected:
        yield connected


def text_content(result) -> str:
    block = result.content[0]
    assert isinstance(block, TextContent)
    return block.text


@pytest.mark.anyio
async def test_lists_expected_tools(client: Client) -> None:
    result = await client.list_tools()

    tools = {tool.name: tool for tool in result.tools}
    assert set(tools) == TOOL_NAMES
    assert tools["createGroup"].input_schema["properties"]["name"]["type"] == "string"
    assert "clear_related_workorder" in tools["updateObservation"].input_schema["properties"]
    assert tools["getWorkorder"].annotations.read_only_hint is True
    assert tools["createWorkorder"].annotations.read_only_hint is False


@pytest.mark.anyio
async def test_group_tools(client: Client) -> None:
    created = await client.call_tool(
        "createGroup",
        {
            "name": "Backend",
            "brief": "Backend API work",
            "description": "Longer backend context.",
        },
    )

    assert created.is_error is False
    assert created.structured_content is not None
    assert created.structured_content["success"] is True
    assert created.structured_content["group"]["shorthand"] == "A"
    assert created.structured_content["group"]["has_description"] is True

    brief = await client.call_tool("getGroupBrief", {"name_or_shorthand": "a"})
    description = await client.call_tool("getGroupDesc", {"name_or_shorthand": "A"})
    listed = await client.call_tool("listGroups", {})

    assert brief.is_error is False
    assert text_content(brief) == "Backend API work"
    assert description.is_error is False
    assert text_content(description) == "Longer backend context."
    assert listed.structured_content is not None
    assert listed.structured_content["total"] == 1
    assert listed.structured_content["items"][0]["name"] == "Backend"
    assert "description" not in listed.structured_content["items"][0]


@pytest.mark.anyio
async def test_empty_group_description_returns_empty_string(client: Client) -> None:
    await client.call_tool("createGroup", {"name": "Backend", "brief": "Brief"})

    result = await client.call_tool("getGroupDesc", {"name_or_shorthand": "A"})

    assert result.is_error is False
    assert text_content(result) == ""


@pytest.mark.anyio
async def test_duplicate_group_returns_tool_error(client: Client) -> None:
    await client.call_tool("createGroup", {"name": "Backend", "brief": "Brief"})

    result = await client.call_tool("createGroup", {"name": "backend", "brief": "Brief"})

    assert result.is_error is True
    assert "already exists" in text_content(result)
    assert result.structured_content is None


@pytest.mark.anyio
async def test_workorder_lifecycle_tools(client: Client) -> None:
    await client.call_tool("createGroup", {"name": "Backend", "brief": "Brief"})
    created = await client.call_tool(
        "createWorkorder",
        {
            "group": "A",
            "title": "Fix login",
            "brief": "Login fails",
            "description": "Longer details",
            "kind": "bug",
            "status": "open",
        },
    )

    assert created.is_error is False
    assert created.structured_content is not None
    assert created.structured_content["workorder_id"] == "A-1"
    assert created.structured_content["kind"] == "bug"

    fetched = await client.call_tool("getWorkorder", {"workorder_id": "a-1"})
    updated = await client.call_tool(
        "updateWorkorder",
        {
            "workorder_id": "A-1",
            "status": "in_progress",
            "description": "",
        },
    )
    listed = await client.call_tool(
        "listWorkorders",
        {"group": "A", "status": "in_progress"},
    )
    history = await client.call_tool("getWorkorderHistory", {"workorder_id": "A-1"})

    assert fetched.structured_content is not None
    assert fetched.structured_content["description"] == "Longer details"
    assert updated.structured_content is not None
    assert updated.structured_content["status"] == "in_progress"
    assert updated.structured_content["description"] == ""
    assert listed.structured_content is not None
    assert listed.structured_content["total"] == 1
    assert listed.structured_content["items"][0]["workorder_id"] == "A-1"
    assert history.structured_content is not None
    assert [entry["action"] for entry in history.structured_content["items"]] == [
        "updated",
        "created",
    ]


@pytest.mark.anyio
async def test_workorder_error_is_actionable(client: Client) -> None:
    result = await client.call_tool(
        "createWorkorder",
        {"group": "Missing", "title": "Title", "brief": "Brief"},
    )

    assert result.is_error is True
    assert "Group 'Missing' was not found" in text_content(result)
    assert "listGroups" in text_content(result)


@pytest.mark.anyio
async def test_observation_tools(client: Client) -> None:
    await client.call_tool("createGroup", {"name": "Backend", "brief": "Brief"})
    await client.call_tool("createGroup", {"name": "Frontend", "brief": "Brief"})
    await client.call_tool("createWorkorder", {"group": "A", "title": "A1", "brief": "Brief"})
    await client.call_tool("createWorkorder", {"group": "B", "title": "B1", "brief": "Brief"})

    added = await client.call_tool(
        "addObservation",
        {
            "workorder_id": "A-1",
            "observation": "Reuse the parser helper.",
            "related_workorder_id": "B-1",
        },
    )
    listed = await client.call_tool("listObservations", {"workorder_id": "A-1"})
    updated = await client.call_tool(
        "updateObservation",
        {
            "observation_id": 1,
            "observation": "Updated context.",
        },
    )
    cleared = await client.call_tool(
        "updateObservation",
        {
            "observation_id": 1,
            "clear_related_workorder": True,
        },
    )
    history = await client.call_tool("getWorkorderHistory", {"workorder_id": "A-1"})

    assert added.structured_content is not None
    assert added.structured_content["observation_id"] == 1
    assert added.structured_content["related_workorder_id"] == "B-1"
    assert listed.structured_content is not None
    assert listed.structured_content["total"] == 1
    assert updated.structured_content is not None
    assert updated.structured_content["observation"] == "Updated context."
    assert updated.structured_content["related_workorder_id"] == "B-1"
    assert cleared.structured_content is not None
    assert cleared.structured_content["related_workorder_id"] is None
    assert history.structured_content is not None
    assert [entry["action"] for entry in history.structured_content["items"][:3]] == [
        "observation_updated",
        "observation_updated",
        "observation_added",
    ]


@pytest.mark.anyio
async def test_update_observation_rejects_conflicting_link_actions(
    client: Client,
) -> None:
    await client.call_tool("createGroup", {"name": "Backend", "brief": "Brief"})
    await client.call_tool("createWorkorder", {"group": "A", "title": "Title", "brief": "Brief"})
    await client.call_tool(
        "addObservation",
        {"workorder_id": "A-1", "observation": "Context"},
    )

    result = await client.call_tool(
        "updateObservation",
        {
            "observation_id": 1,
            "related_workorder_id": "A-1",
            "clear_related_workorder": True,
        },
    )

    assert result.is_error is True
    assert "not both" in text_content(result)


@pytest.mark.anyio
async def test_invalid_enum_is_rejected_by_schema(client: Client) -> None:
    await client.call_tool("createGroup", {"name": "Backend", "brief": "Brief"})

    result = await client.call_tool(
        "createWorkorder",
        {
            "group": "A",
            "title": "Title",
            "brief": "Brief",
            "kind": "not-a-kind",
        },
    )

    assert result.is_error is True


@pytest.mark.anyio
async def test_servers_use_independent_project_databases(tmp_path: Path) -> None:
    first_path = tmp_path / "first" / ".agents" / "workorders.sqlite"
    second_path = tmp_path / "second" / ".agents" / "workorders.sqlite"
    first_server = create_server(Settings(project_root=tmp_path / "first", db_path=first_path))
    second_server = create_server(Settings(project_root=tmp_path / "second", db_path=second_path))

    async with Client(first_server) as first_client:
        first = await first_client.call_tool(
            "createGroup",
            {"name": "Backend", "brief": "Brief"},
        )
    async with Client(second_server) as second_client:
        second = await second_client.call_tool(
            "createGroup",
            {"name": "Backend", "brief": "Brief"},
        )

    assert first.structured_content is not None
    assert second.structured_content is not None
    assert first.structured_content["group"]["shorthand"] == "A"
    assert second.structured_content["group"]["shorthand"] == "A"
    assert first_path.exists()
    assert second_path.exists()
    assert first_path != second_path


@pytest.mark.anyio
async def test_nul_text_and_boolean_integer_arguments_are_rejected(
    client: Client,
) -> None:
    nul_group = await client.call_tool(
        "createGroup",
        {"name": "Bad\x00Name", "brief": "Brief"},
    )
    boolean_limit = await client.call_tool(
        "listWorkorders",
        {"limit": True},
    )

    assert nul_group.is_error is True
    assert "NUL" in text_content(nul_group)
    assert boolean_limit.is_error is True


@pytest.mark.anyio
async def test_boolean_observation_id_is_rejected(client: Client) -> None:
    await client.call_tool("createGroup", {"name": "Backend", "brief": "Brief"})
    await client.call_tool(
        "createWorkorder",
        {"group": "A", "title": "Title", "brief": "Brief"},
    )
    await client.call_tool(
        "addObservation",
        {"workorder_id": "A-1", "observation": "Context"},
    )

    result = await client.call_tool(
        "updateObservation",
        {"observation_id": True, "observation": "Changed"},
    )

    assert result.is_error is True


@pytest.mark.anyio
async def test_oversized_numeric_and_identifier_arguments_are_rejected(
    client: Client,
) -> None:
    huge_id = await client.call_tool(
        "getWorkorder",
        {"workorder_id": "A-" + "9" * 1000},
    )
    huge_observation_id = await client.call_tool(
        "updateObservation",
        {"observation_id": 2**63, "observation": "Changed"},
    )
    huge_offset = await client.call_tool(
        "listWorkorders",
        {"offset": 10**100},
    )

    assert huge_id.is_error is True
    assert huge_observation_id.is_error is True
    assert huge_offset.is_error is True


def test_sqlite_errors_become_tool_errors() -> None:
    @_tool_errors
    def fail() -> None:
        raise sqlite3.OperationalError("database is locked")

    with pytest.raises(ToolError, match="database is locked"):
        fail()
