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
    "updateGroup",
    "archiveGroup",
    "createWorkorder",
    "createWorkorders",
    "getWorkorder",
    "listWorkorders",
    "updateWorkorder",
    "completeWorkorder",
    "archiveWorkorder",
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
    refetched = await client.call_tool("getWorkorder", {"workorder_id": "A-1"})
    listed = await client.call_tool(
        "listWorkorders",
        {"group": "A", "status": "in_progress"},
    )
    history = await client.call_tool("getWorkorderHistory", {"workorder_id": "A-1"})

    assert fetched.structured_content is not None
    assert fetched.structured_content["description"] == "Longer details"
    assert updated.structured_content is not None
    assert updated.structured_content["status"] == "in_progress"
    assert "description" not in updated.structured_content
    assert refetched.structured_content is not None
    assert refetched.structured_content["description"] == ""
    assert listed.structured_content is not None
    assert listed.structured_content["total"] == 1
    assert listed.structured_content["items"][0]["workorder_id"] == "A-1"
    assert history.structured_content is not None
    assert [entry["action"] for entry in history.structured_content["items"]] == [
        "updated",
        "created",
    ]


@pytest.mark.anyio
async def test_create_workorders_tool_returns_ids_in_input_order(client: Client) -> None:
    await client.call_tool("createGroup", {"name": "Backend", "brief": "Brief"})

    created = await client.call_tool(
        "createWorkorders",
        {
            "group": "A",
            "items": [
                {"title": "First", "brief": "Brief", "kind": "bug"},
                {"title": "Second", "brief": "Brief", "description": "Context"},
                {"title": "Third", "brief": "Brief", "status": "in_progress"},
            ],
        },
    )

    assert created.is_error is False
    assert created.structured_content is not None
    assert created.structured_content["count"] == 3
    assert [item["workorder_id"] for item in created.structured_content["items"]] == [
        "A-1",
        "A-2",
        "A-3",
    ]
    assert [item["kind"] for item in created.structured_content["items"]] == [
        "bug",
        "task",
        "task",
    ]


@pytest.mark.anyio
async def test_create_workorders_tool_rejects_invalid_item_atomically(
    client: Client,
) -> None:
    await client.call_tool("createGroup", {"name": "Backend", "brief": "Brief"})

    result = await client.call_tool(
        "createWorkorders",
        {
            "group": "A",
            "items": [
                {"title": "First", "brief": "Brief"},
                {"title": "", "brief": "Brief"},
            ],
        },
    )
    listed = await client.call_tool("listWorkorders", {})

    assert result.is_error is True
    assert listed.structured_content is not None
    assert listed.structured_content["total"] == 0


@pytest.mark.anyio
async def test_mutations_return_the_compact_summary_shape(client: Client) -> None:
    await client.call_tool("createGroup", {"name": "Backend", "brief": "Brief"})

    created = await client.call_tool(
        "createWorkorder",
        {
            "group": "A",
            "title": "Title",
            "brief": "Brief",
            "description": "Longer details",
        },
    )
    updated = await client.call_tool(
        "updateWorkorder",
        {"workorder_id": "A-1", "title": "Updated"},
    )
    fetched = await client.call_tool("getWorkorder", {"workorder_id": "A-1"})

    assert created.structured_content is not None
    assert created.structured_content["workorder_id"] == "A-1"
    assert "description" not in created.structured_content
    assert "created_at" not in created.structured_content
    assert updated.structured_content is not None
    assert "description" not in updated.structured_content
    assert fetched.structured_content is not None
    assert fetched.structured_content["title"] == "Updated"
    assert fetched.structured_content["description"] == "Longer details"


@pytest.mark.anyio
async def test_large_description_mutation_payload_is_bounded(client: Client) -> None:
    await client.call_tool("createGroup", {"name": "Backend", "brief": "Brief"})
    description = "x" * 100_000

    created = await client.call_tool(
        "createWorkorder",
        {
            "group": "A",
            "title": "Large",
            "brief": "Brief",
            "description": description,
        },
    )
    history = await client.call_tool("getWorkorderHistory", {"workorder_id": "A-1"})

    assert created.structured_content is not None
    assert len(text_content(created)) < 2_000
    assert history.structured_content is not None
    created_event = history.structured_content["items"][0]
    marker = created_event["changes"]["description"]["to"]
    assert marker["truncated"] is True
    assert marker["length"] == 100_000
    assert len(text_content(history)) < 2_000


@pytest.mark.anyio
async def test_tags_are_returned_filterable_and_removable(client: Client) -> None:
    await client.call_tool("createGroup", {"name": "Backend", "brief": "Brief"})
    await client.call_tool(
        "createWorkorders",
        {
            "group": "A",
            "items": [
                {"title": "Docs hook", "brief": "Brief", "tags": ["Docs", "hook"]},
                {"title": "Docs only", "brief": "Brief", "tags": ["docs"]},
            ],
        },
    )

    filtered = await client.call_tool("listWorkorders", {"tags": ["docs", "hook"]})
    updated = await client.call_tool(
        "updateWorkorder",
        {"workorder_id": "A-1", "tags": ["ctest"]},
    )
    cleared = await client.call_tool(
        "updateWorkorder",
        {"workorder_id": "A-1", "tags": []},
    )
    fetched = await client.call_tool("getWorkorder", {"workorder_id": "A-1"})

    assert filtered.structured_content is not None
    assert [item["workorder_id"] for item in filtered.structured_content["items"]] == ["A-1"]
    assert filtered.structured_content["items"][0]["tags"] == ["docs", "hook"]
    assert updated.structured_content is not None
    assert updated.structured_content["tags"] == ["ctest"]
    assert cleared.structured_content is not None
    assert cleared.structured_content["tags"] == []
    assert fetched.structured_content is not None
    assert fetched.structured_content["tags"] == []


@pytest.mark.anyio
async def test_group_and_workorder_lifecycle_tools(client: Client) -> None:
    await client.call_tool(
        "createGroup",
        {"name": "Backend", "brief": "Old brief"},
    )
    await client.call_tool("createWorkorder", {"group": "A", "title": "Task", "brief": "Brief"})

    updated = await client.call_tool(
        "updateGroup",
        {"name_or_shorthand": "A", "brief": "New brief", "description": "Context"},
    )
    archive_group = await client.call_tool("archiveGroup", {"name_or_shorthand": "A"})
    groups_hidden = await client.call_tool("listGroups", {})
    workorders_hidden = await client.call_tool("listWorkorders", {})
    workorders_visible = await client.call_tool("listWorkorders", {"include_archived": True})
    fetched = await client.call_tool("getWorkorder", {"workorder_id": "A-1"})
    restore_group = await client.call_tool(
        "archiveGroup",
        {"name_or_shorthand": "A", "archived": False},
    )
    archive_workorder = await client.call_tool("archiveWorkorder", {"workorder_id": "A-1"})
    workorders_after_archive = await client.call_tool("listWorkorders", {})
    restored_workorder = await client.call_tool(
        "archiveWorkorder",
        {"workorder_id": "A-1", "archived": False},
    )

    assert updated.structured_content is not None
    assert updated.structured_content["brief"] == "New brief"
    assert archive_group.structured_content is not None
    assert archive_group.structured_content["archived_at"] is not None
    assert groups_hidden.structured_content is not None
    assert groups_hidden.structured_content["total"] == 0
    assert workorders_hidden.structured_content is not None
    assert workorders_hidden.structured_content["total"] == 0
    assert workorders_visible.structured_content is not None
    assert workorders_visible.structured_content["total"] == 1
    assert fetched.structured_content is not None
    assert fetched.structured_content["archived_at"] is not None
    assert fetched.structured_content["archived_by"] == "group"
    assert (
        fetched.structured_content["group_archived_at"]
        == (fetched.structured_content["archived_at"])
    )
    assert workorders_visible.structured_content["items"][0]["archived_by"] == "group"
    assert restore_group.structured_content is not None
    assert restore_group.structured_content["archived_at"] is None
    assert archive_workorder.structured_content is not None
    assert archive_workorder.structured_content["archived_at"] is not None
    assert archive_workorder.structured_content["archived_by"] == "workorder"
    assert archive_workorder.structured_content["group_archived_at"] is None
    assert workorders_after_archive.structured_content is not None
    assert workorders_after_archive.structured_content["total"] == 0
    assert restored_workorder.structured_content is not None
    assert restored_workorder.structured_content["archived_at"] is None


@pytest.mark.anyio
async def test_completion_rejects_open_blockers(client: Client) -> None:
    await client.call_tool("createGroup", {"name": "Backend", "brief": "Brief"})
    await client.call_tool("createWorkorder", {"group": "A", "title": "Blocker", "brief": "Brief"})
    await client.call_tool(
        "createWorkorder",
        {"group": "A", "title": "Blocked", "brief": "Brief", "blocked_by": ["A-1"]},
    )

    complete = await client.call_tool(
        "completeWorkorder",
        {"workorder_id": "A-2", "observation": "premature"},
    )
    update = await client.call_tool(
        "updateWorkorder",
        {"workorder_id": "A-2", "status": "done"},
    )
    create = await client.call_tool(
        "createWorkorder",
        {
            "group": "A",
            "title": "Done but blocked",
            "brief": "Brief",
            "status": "done",
            "blocked_by": ["A-1"],
        },
    )

    for result in (complete, update, create):
        assert result.is_error is True
        assert "blocked by A-1" in text_content(result)

    unchanged = await client.call_tool("getWorkorder", {"workorder_id": "A-2"})
    assert unchanged.structured_content is not None
    assert unchanged.structured_content["status"] == "open"
    assert unchanged.structured_content["observation_count"] == 0
    assert unchanged.structured_content["links"]["is_blocked"] is True

    await client.call_tool("completeWorkorder", {"workorder_id": "A-1"})
    completed = await client.call_tool("completeWorkorder", {"workorder_id": "A-2"})
    assert completed.is_error is False


@pytest.mark.anyio
async def test_writes_to_archived_groups_are_rejected_by_tools(client: Client) -> None:
    await client.call_tool("createGroup", {"name": "Backend", "brief": "Brief"})
    await client.call_tool("createWorkorder", {"group": "A", "title": "Task", "brief": "Brief"})
    await client.call_tool("archiveGroup", {"name_or_shorthand": "A"})

    create = await client.call_tool(
        "createWorkorder",
        {"group": "A", "title": "Hidden task", "brief": "Brief"},
    )
    batch = await client.call_tool(
        "createWorkorders",
        {"group": "A", "items": [{"title": "Hidden batch", "brief": "Brief"}]},
    )
    update = await client.call_tool(
        "updateWorkorder",
        {"workorder_id": "A-1", "status": "in_progress"},
    )
    complete = await client.call_tool("completeWorkorder", {"workorder_id": "A-1"})

    for result in (create, batch, update, complete):
        assert result.is_error is True
        assert "archived" in text_content(result)
        assert "archiveGroup" in text_content(result)

    unarchived = await client.call_tool(
        "archiveGroup",
        {"name_or_shorthand": "A", "archived": False},
    )
    created = await client.call_tool(
        "createWorkorder",
        {"group": "A", "title": "Visible task", "brief": "Brief"},
    )

    assert unarchived.is_error is False
    assert created.is_error is False
    assert created.structured_content is not None
    assert created.structured_content["workorder_id"] == "A-2"


@pytest.mark.anyio
async def test_closed_at_is_returned_and_filterable(client: Client) -> None:
    await client.call_tool("createGroup", {"name": "Backend", "brief": "Brief"})
    await client.call_tool("createWorkorder", {"group": "A", "title": "Task", "brief": "Brief"})
    completed = await client.call_tool("completeWorkorder", {"workorder_id": "A-1"})
    closed = await client.call_tool("listWorkorders", {"status": "done"})
    nothing = await client.call_tool(
        "listWorkorders",
        {"closed_after": "2999-01-01T00:00:00Z"},
    )

    assert completed.structured_content is not None
    closed_at = completed.structured_content["closed_at"]
    assert closed_at is not None
    assert closed.structured_content is not None
    assert closed.structured_content["items"][0]["closed_at"] == closed_at
    assert nothing.structured_content is not None
    assert nothing.structured_content["total"] == 0


@pytest.mark.anyio
async def test_blocking_links_are_visible_from_both_workorders(client: Client) -> None:
    await client.call_tool("createGroup", {"name": "Backend", "brief": "Brief"})
    await client.call_tool("createWorkorder", {"group": "A", "title": "Decision", "brief": "Brief"})
    await client.call_tool(
        "createWorkorder",
        {
            "group": "A",
            "title": "Depends on decision",
            "brief": "Brief",
            "blocked_by": ["A-1"],
            "relates_to": ["A-1"],
        },
    )

    blocked = await client.call_tool("getWorkorder", {"workorder_id": "A-2"})
    blocker = await client.call_tool("getWorkorder", {"workorder_id": "A-1"})
    cleared = await client.call_tool(
        "updateWorkorder",
        {"workorder_id": "A-2", "blocked_by": []},
    )
    missing = await client.call_tool(
        "updateWorkorder",
        {"workorder_id": "A-2", "relates_to": ["A-9"]},
    )

    assert blocked.structured_content is not None
    assert [link["workorder_id"] for link in blocked.structured_content["links"]["blocked_by"]] == [
        "A-1"
    ]
    assert blocked.structured_content["links"]["is_blocked"] is True
    assert [link["workorder_id"] for link in blocked.structured_content["links"]["relates"]] == [
        "A-1"
    ]
    assert blocker.structured_content is not None
    assert [link["workorder_id"] for link in blocker.structured_content["links"]["blocks"]] == [
        "A-2"
    ]
    assert cleared.is_error is False
    refetched = await client.call_tool("getWorkorder", {"workorder_id": "A-2"})
    assert refetched.structured_content is not None
    assert refetched.structured_content["links"]["blocked_by"] == []
    assert missing.is_error is True
    assert "A-9" in text_content(missing)


@pytest.mark.anyio
async def test_text_search_tools(client: Client) -> None:
    await client.call_tool(
        "createGroup",
        {"name": "Format Gate", "brief": "Clang-format work"},
    )
    await client.call_tool(
        "createWorkorders",
        {
            "group": "A",
            "items": [
                {
                    "title": "Resolve stale rationale",
                    "brief": "Hook docs",
                    "description": "The 'for CI' rationale is outdated.",
                },
                {"title": "Unrelated", "brief": "Other work"},
            ],
        },
    )
    await client.call_tool(
        "addObservation",
        {"workorder_id": "A-2", "observation": "Secret observation token"},
    )

    by_description = await client.call_tool("listWorkorders", {"query": "for ci"})
    by_observation = await client.call_tool("listWorkorders", {"query": "secret observation"})
    groups = await client.call_tool("listGroups", {"query": "clang"})
    no_match_groups = await client.call_tool("listGroups", {"query": "missing"})

    assert by_description.structured_content is not None
    assert [item["workorder_id"] for item in by_description.structured_content["items"]] == ["A-1"]
    assert by_observation.structured_content is not None
    assert by_observation.structured_content["total"] == 0
    assert groups.structured_content is not None
    assert [item["name"] for item in groups.structured_content["items"]] == ["Format Gate"]
    assert no_match_groups.structured_content is not None
    assert no_match_groups.structured_content["total"] == 0


@pytest.mark.anyio
async def test_list_workorders_ranks_queries_by_relevance_by_default(client: Client) -> None:
    await client.call_tool("createGroup", {"name": "Backend", "brief": "Brief"})
    await client.call_tool(
        "createWorkorders",
        {
            "group": "A",
            "items": [
                {"title": "zqx alpha keyword", "brief": "Brief one"},
                {
                    "title": "Other",
                    "brief": "Other brief",
                    "description": "zqx alpha keyword",
                },
            ],
        },
    )

    ranked = await client.call_tool("listWorkorders", {"query": "alpha keyword"})
    explicit = await client.call_tool(
        "listWorkorders",
        {"query": "alpha keyword", "sort": "relevance"},
    )
    overridden = await client.call_tool(
        "listWorkorders",
        {"query": "alpha keyword", "sort": "updated"},
    )
    missing = await client.call_tool("listWorkorders", {"sort": "relevance"})

    assert ranked.structured_content is not None
    assert [item["workorder_id"] for item in ranked.structured_content["items"]] == [
        "A-1",
        "A-2",
    ]
    assert explicit.structured_content is not None
    assert [item["workorder_id"] for item in explicit.structured_content["items"]] == [
        "A-1",
        "A-2",
    ]
    assert overridden.structured_content is not None
    assert [item["workorder_id"] for item in overridden.structured_content["items"]] == [
        "A-2",
        "A-1",
    ]
    assert missing.is_error is True
    assert "requires a query" in text_content(missing)


@pytest.mark.anyio
async def test_complete_workorder_tool_records_evidence_atomically(client: Client) -> None:
    await client.call_tool("createGroup", {"name": "Backend", "brief": "Brief"})
    await client.call_tool("createWorkorder", {"group": "A", "title": "Verify", "brief": "Brief"})

    completed = await client.call_tool(
        "completeWorkorder",
        {
            "workorder_id": "A-1",
            "observation": "Verified with clang-format 23.1.5.",
        },
    )
    observations = await client.call_tool("listObservations", {"workorder_id": "A-1"})
    history = await client.call_tool("getWorkorderHistory", {"workorder_id": "A-1"})
    repeat = await client.call_tool("completeWorkorder", {"workorder_id": "A-1"})

    assert completed.structured_content is not None
    assert completed.structured_content["status"] == "done"
    assert observations.structured_content is not None
    assert observations.structured_content["total"] == 1
    assert observations.structured_content["items"][0]["observation"] == (
        "Verified with clang-format 23.1.5."
    )
    assert history.structured_content is not None
    assert [entry["action"] for entry in history.structured_content["items"]] == [
        "observation_added",
        "updated",
        "created",
    ]
    assert repeat.is_error is True
    assert "already done" in text_content(repeat)


@pytest.mark.anyio
async def test_priority_and_sort_tools(client: Client) -> None:
    await client.call_tool("createGroup", {"name": "Backend", "brief": "Brief"})
    await client.call_tool(
        "createWorkorders",
        {
            "group": "A",
            "items": [
                {"title": "Unprioritized", "brief": "Brief"},
                {"title": "Later", "brief": "Brief", "priority": 2},
                {"title": "Sooner", "brief": "Brief", "priority": 1},
            ],
        },
    )

    by_priority = await client.call_tool("listWorkorders", {"sort": "priority"})
    by_id = await client.call_tool("listWorkorders", {"sort": "id"})
    cleared = await client.call_tool(
        "updateWorkorder",
        {"workorder_id": "A-2", "clear_priority": True},
    )

    assert by_priority.structured_content is not None
    assert [item["workorder_id"] for item in by_priority.structured_content["items"]] == [
        "A-3",
        "A-2",
        "A-1",
    ]
    assert by_priority.structured_content["items"][0]["priority"] == 1
    assert by_id.structured_content is not None
    assert [item["workorder_id"] for item in by_id.structured_content["items"]] == [
        "A-1",
        "A-2",
        "A-3",
    ]
    assert cleared.structured_content is not None
    assert cleared.structured_content["priority"] is None


@pytest.mark.anyio
async def test_priority_and_clear_conflict_is_rejected(client: Client) -> None:
    await client.call_tool("createGroup", {"name": "Backend", "brief": "Brief"})
    await client.call_tool("createWorkorder", {"group": "A", "title": "Title", "brief": "Brief"})

    result = await client.call_tool(
        "updateWorkorder",
        {"workorder_id": "A-1", "priority": 1, "clear_priority": True},
    )

    assert result.is_error is True
    assert "not both" in text_content(result)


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
