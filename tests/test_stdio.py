from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from mcp import Client, StdioServerParameters


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_stdio_server_uses_nested_project_root(tmp_path: Path) -> None:
    project = tmp_path / "project"
    nested = project / "src" / "package"
    nested.mkdir(parents=True)
    (project / ".git").mkdir()

    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "workorder_mcp"],
        cwd=nested,
    )

    async with Client(parameters) as client:
        tools = await client.list_tools()
        created_group = await client.call_tool(
            "createGroup",
            {"name": "Backend", "brief": "Backend work"},
        )
        created_workorder = await client.call_tool(
            "createWorkorder",
            {
                "group": "A",
                "title": "Fix login",
                "brief": "Login fails",
                "kind": "bug",
            },
        )

    tool_names = {tool.name for tool in tools.tools}
    assert {"createGroup", "createWorkorder", "listWorkorders"} <= tool_names
    assert created_group.structured_content is not None
    assert created_group.structured_content["group"]["shorthand"] == "A"
    assert created_workorder.structured_content is not None
    assert created_workorder.structured_content["workorder_id"] == "A-1"
    assert (project / ".agents" / "workorders.sqlite").exists()
    assert (project / ".agents" / ".gitignore").read_text(encoding="utf-8") == "*\n"
    assert not (nested / ".agents").exists()


def test_cli_corrupt_database_fails_cleanly(tmp_path: Path) -> None:
    agents = tmp_path / ".agents"
    agents.mkdir()
    (agents / "workorders.sqlite").write_bytes(b"not a database")

    result = subprocess.run(
        [sys.executable, "-m", "workorder_mcp"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )

    assert result.returncode == 1
    assert "Traceback" not in result.stderr
    assert "Could not open database" in result.stderr


@pytest.mark.anyio
async def test_stdio_db_override(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / ".git").mkdir()
    override = tmp_path / "override" / "custom.sqlite"
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "workorder_mcp", "--db", str(override)],
        cwd=project,
    )

    async with Client(parameters) as client:
        created = await client.call_tool(
            "createGroup",
            {"name": "Backend", "brief": "Brief"},
        )

    assert created.structured_content is not None
    assert created.structured_content["group"]["shorthand"] == "A"
    assert override.exists()
    assert not (project / ".agents" / "workorders.sqlite").exists()
