"""MCP server exposing workorder tools."""

from __future__ import annotations

import argparse
import sqlite3
import sys
from collections.abc import Callable
from functools import wraps
from pathlib import Path
from typing import Annotated, Any

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from workorder_mcp import __version__
from workorder_mcp.config import Settings, load_settings
from workorder_mcp.db import Database
from workorder_mcp.errors import WorkorderError
from workorder_mcp.groups import (
    DEFAULT_GROUP_PAGE_SIZE,
    MAX_GROUP_BRIEF_LENGTH,
    MAX_GROUP_DESCRIPTION_LENGTH,
    MAX_GROUP_NAME_LENGTH,
    MAX_GROUP_PAGE_SIZE,
    GroupRepository,
)
from workorder_mcp.identifiers import MAX_WORKORDER_ID_LENGTH
from workorder_mcp.models import (
    Group,
    GroupPage,
    HistoryPage,
    Observation,
    ObservationPage,
    Workorder,
    WorkorderKind,
    WorkorderPage,
    WorkorderStatus,
    WorkorderSummary,
)
from workorder_mcp.observations import (
    DEFAULT_OBSERVATION_PAGE_SIZE,
    MAX_OBSERVATION_LENGTH,
    MAX_OBSERVATION_PAGE_SIZE,
    UNSET,
    ObservationRepository,
)
from workorder_mcp.schemas import (
    CreateGroupResult,
    GroupPageResult,
    GroupSummaryResult,
    HistoryEntryResult,
    HistoryPageResult,
    ObservationPageResult,
    ObservationResult,
    WorkorderPageResult,
    WorkorderResult,
    WorkorderSummaryResult,
)
from workorder_mcp.validation import SQLITE_MAX_INT
from workorder_mcp.workorders import (
    DEFAULT_WORKORDER_PAGE_SIZE,
    MAX_HISTORY_PAGE_SIZE,
    MAX_WORKORDER_BRIEF_LENGTH,
    MAX_WORKORDER_DESCRIPTION_LENGTH,
    MAX_WORKORDER_PAGE_SIZE,
    MAX_WORKORDER_TITLE_LENGTH,
    WorkorderRepository,
)

INSTRUCTIONS = """
Track repository-local workorders without loading unnecessary context.

Use listGroups and listWorkorders for compact discovery. Fetch long descriptions,
history, and observations only when they are needed. Use observations to record
durable cross-workorder context, and update statuses as work progresses.
""".strip()

READ_ONLY = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)
CREATE = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=False,
    open_world_hint=False,
)
UPDATE = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=True,
    idempotent_hint=True,
    open_world_hint=False,
)


def create_server(settings: Settings | None = None) -> MCPServer:
    """Create and configure the workorder MCP server."""

    resolved = settings or load_settings()
    database = Database(resolved.db_path)
    database.initialize()

    groups = GroupRepository(database)
    workorders = WorkorderRepository(database)
    observations = ObservationRepository(database)

    server = MCPServer(
        "workorder",
        instructions=INSTRUCTIONS,
        version=__version__,
    )
    _register_tools(server, groups, workorders, observations)
    return server


def main() -> None:
    """Run the workorder MCP server over stdio."""

    parser = argparse.ArgumentParser(
        prog="workorder-mcp",
        description="Repository-local workorder tracking over MCP.",
    )
    parser.add_argument(
        "--db",
        type=Path,
        help="Override the workorder database path.",
    )
    args = parser.parse_args()

    settings = load_settings()
    if args.db is not None:
        override = args.db.expanduser()
        if not override.is_absolute():
            override = Path.cwd() / override
        settings = Settings(
            project_root=settings.project_root,
            db_path=override.resolve(),
        )

    try:
        create_server(settings).run()
    except WorkorderError as exc:
        print(f"workorder-mcp: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


def _register_tools(
    server: MCPServer,
    groups: GroupRepository,
    workorders: WorkorderRepository,
    observations: ObservationRepository,
) -> None:
    @server.tool(
        name="createGroup",
        title="Create Workorder Group",
        annotations=CREATE,
    )
    @_tool_errors
    def create_group(
        name: Annotated[
            str,
            Field(
                description="Unique group name, case-insensitive.",
                min_length=1,
                max_length=MAX_GROUP_NAME_LENGTH,
            ),
        ],
        brief: Annotated[
            str,
            Field(
                description="Short summary of the group's purpose.",
                min_length=1,
                max_length=MAX_GROUP_BRIEF_LENGTH,
            ),
        ],
        description: Annotated[
            str | None,
            Field(
                description="Optional long description, fetched separately.",
                max_length=MAX_GROUP_DESCRIPTION_LENGTH,
            ),
        ] = None,
    ) -> CreateGroupResult:
        """Create a workorder group.

        Group shorthands are generated automatically and returned with the group.
        """

        group = groups.create_group(name, brief, description)
        return CreateGroupResult(success=True, group=_group_summary(group))

    @server.tool(
        name="getGroupBrief",
        title="Get Group Brief",
        annotations=READ_ONLY,
    )
    @_tool_errors
    def get_group_brief(
        name_or_shorthand: Annotated[
            str,
            Field(
                description="Group name or shorthand.",
                min_length=1,
                max_length=MAX_GROUP_NAME_LENGTH,
            ),
        ],
    ) -> str:
        """Return only a group's short brief.

        Use getGroupDesc when the long description is needed.
        """

        return groups.get_group_brief(name_or_shorthand)

    @server.tool(
        name="getGroupDesc",
        title="Get Group Description",
        annotations=READ_ONLY,
    )
    @_tool_errors
    def get_group_description(
        name_or_shorthand: Annotated[
            str,
            Field(
                description="Group name or shorthand.",
                min_length=1,
                max_length=MAX_GROUP_NAME_LENGTH,
            ),
        ],
    ) -> str:
        """Return a group's long description, or an empty string if none exists."""

        return groups.get_group_description(name_or_shorthand)

    @server.tool(
        name="listGroups",
        title="List Workorder Groups",
        annotations=READ_ONLY,
    )
    @_tool_errors
    def list_groups(
        limit: Annotated[
            int,
            Field(
                description="Maximum groups to return.",
                ge=1,
                strict=True,
                le=MAX_GROUP_PAGE_SIZE,
            ),
        ] = DEFAULT_GROUP_PAGE_SIZE,
        offset: Annotated[
            int,
            Field(
                description="Number of groups to skip.",
                ge=0,
                le=SQLITE_MAX_INT,
                strict=True,
            ),
        ] = 0,
    ) -> GroupPageResult:
        """List group summaries and shorthands without long descriptions."""

        return _group_page(groups.list_groups(limit=limit, offset=offset))

    @server.tool(
        name="createWorkorder",
        title="Create Workorder",
        annotations=CREATE,
    )
    @_tool_errors
    def create_workorder(
        group: Annotated[
            str,
            Field(
                description="Group name or shorthand.",
                min_length=1,
                max_length=MAX_GROUP_NAME_LENGTH,
            ),
        ],
        title: Annotated[
            str,
            Field(
                description="Short workorder title.",
                min_length=1,
                max_length=MAX_WORKORDER_TITLE_LENGTH,
            ),
        ],
        brief: Annotated[
            str,
            Field(
                description="Short task summary.",
                min_length=1,
                max_length=MAX_WORKORDER_BRIEF_LENGTH,
            ),
        ],
        description: Annotated[
            str | None,
            Field(
                description="Optional long task details.",
                max_length=MAX_WORKORDER_DESCRIPTION_LENGTH,
            ),
        ] = None,
        kind: Annotated[
            WorkorderKind,
            Field(description="Workorder category."),
        ] = WorkorderKind.TASK,
        status: Annotated[
            WorkorderStatus,
            Field(description="Initial lifecycle state."),
        ] = WorkorderStatus.OPEN,
    ) -> WorkorderResult:
        """Create a workorder in a group.

        The returned workorder_id is a stable group-number ID such as A-1.
        """

        workorder = workorders.create_workorder(
            group,
            title,
            brief,
            description,
            kind,
            status,
        )
        return _workorder(workorder)

    @server.tool(
        name="getWorkorder",
        title="Get Workorder",
        annotations=READ_ONLY,
    )
    @_tool_errors
    def get_workorder(
        workorder_id: Annotated[
            str,
            Field(
                description="Public workorder ID such as A-1.",
                min_length=3,
                max_length=MAX_WORKORDER_ID_LENGTH,
            ),
        ],
    ) -> WorkorderResult:
        """Return full details for one workorder.

        Prefer listWorkorders for broad scans because this includes the long description.
        """

        return _workorder(workorders.get_workorder(workorder_id))

    @server.tool(
        name="listWorkorders",
        title="List Workorders",
        annotations=READ_ONLY,
    )
    @_tool_errors
    def list_workorders(
        group: Annotated[
            str | None,
            Field(
                description="Optional group name or shorthand.",
                max_length=MAX_GROUP_NAME_LENGTH,
            ),
        ] = None,
        status: Annotated[
            WorkorderStatus | None,
            Field(description="Optional status filter."),
        ] = None,
        kind: Annotated[
            WorkorderKind | None,
            Field(description="Optional kind filter."),
        ] = None,
        limit: Annotated[
            int,
            Field(
                description="Maximum workorders to return.",
                ge=1,
                strict=True,
                le=MAX_WORKORDER_PAGE_SIZE,
            ),
        ] = DEFAULT_WORKORDER_PAGE_SIZE,
        offset: Annotated[
            int,
            Field(
                description="Number of workorders to skip.",
                ge=0,
                le=SQLITE_MAX_INT,
                strict=True,
            ),
        ] = 0,
    ) -> WorkorderPageResult:
        """List compact workorder summaries, newest activity first.

        Long descriptions are omitted. Use getWorkorder for one full record.
        """

        return _workorder_page(
            workorders.list_workorders(
                group=group,
                status=status,
                kind=kind,
                limit=limit,
                offset=offset,
            )
        )

    @server.tool(
        name="updateWorkorder",
        title="Update Workorder",
        annotations=UPDATE,
    )
    @_tool_errors
    def update_workorder(
        workorder_id: Annotated[
            str,
            Field(
                description="Public workorder ID such as A-1.",
                min_length=3,
                max_length=MAX_WORKORDER_ID_LENGTH,
            ),
        ],
        title: Annotated[
            str | None,
            Field(
                description="New title; omit to leave unchanged.",
                max_length=MAX_WORKORDER_TITLE_LENGTH,
            ),
        ] = None,
        brief: Annotated[
            str | None,
            Field(
                description="New brief; omit to leave unchanged.",
                max_length=MAX_WORKORDER_BRIEF_LENGTH,
            ),
        ] = None,
        description: Annotated[
            str | None,
            Field(
                description=(
                    "New description; omit to leave unchanged, pass an empty string to clear."
                ),
                max_length=MAX_WORKORDER_DESCRIPTION_LENGTH,
            ),
        ] = None,
        kind: Annotated[
            WorkorderKind | None,
            Field(description="New kind; omit to leave unchanged."),
        ] = None,
        status: Annotated[
            WorkorderStatus | None,
            Field(description="New status; omit to leave unchanged."),
        ] = None,
    ) -> WorkorderResult:
        """Update workorder fields and append a history event.

        Omit fields to leave them unchanged. Pass description="" to clear it.
        """

        return _workorder(
            workorders.update_workorder(
                workorder_id,
                title=title,
                brief=brief,
                description=description,
                kind=kind,
                status=status,
            )
        )

    @server.tool(
        name="getWorkorderHistory",
        title="Get Workorder History",
        annotations=READ_ONLY,
    )
    @_tool_errors
    def get_workorder_history(
        workorder_id: Annotated[
            str,
            Field(
                description="Public workorder ID such as A-1.",
                min_length=3,
                max_length=MAX_WORKORDER_ID_LENGTH,
            ),
        ],
        limit: Annotated[
            int,
            Field(
                description="Maximum history events to return.",
                ge=1,
                strict=True,
                le=MAX_HISTORY_PAGE_SIZE,
            ),
        ] = DEFAULT_WORKORDER_PAGE_SIZE,
        offset: Annotated[
            int,
            Field(
                description="Number of history events to skip.",
                ge=0,
                le=SQLITE_MAX_INT,
                strict=True,
            ),
        ] = 0,
    ) -> HistoryPageResult:
        """Return immutable workorder history, newest first.

        Use only when change history is needed; normal retrieval is more compact.
        """

        return _history_page(
            workorders.get_workorder_history(
                workorder_id,
                limit=limit,
                offset=offset,
            )
        )

    @server.tool(
        name="addObservation",
        title="Add Workorder Observation",
        annotations=CREATE,
    )
    @_tool_errors
    def add_observation(
        workorder_id: Annotated[
            str,
            Field(
                description="Workorder receiving the note, such as C-4.",
                min_length=3,
                max_length=MAX_WORKORDER_ID_LENGTH,
            ),
        ],
        observation: Annotated[
            str,
            Field(
                description="Durable context for future work.",
                min_length=1,
                max_length=MAX_OBSERVATION_LENGTH,
            ),
        ],
        related_workorder_id: Annotated[
            str | None,
            Field(
                description="Optional workorder whose work informs this note, such as A-1.",
                min_length=3,
                max_length=MAX_WORKORDER_ID_LENGTH,
            ),
        ] = None,
    ) -> ObservationResult:
        """Attach durable context to a workorder.

        Use related_workorder_id to record a structured cross-workorder reference.
        """

        return _observation(
            observations.add_observation(
                workorder_id,
                observation,
                related_workorder_id,
            )
        )

    @server.tool(
        name="updateObservation",
        title="Update Workorder Observation",
        annotations=UPDATE,
    )
    @_tool_errors
    def update_observation(
        observation_id: Annotated[
            int,
            Field(
                description="Numeric observation ID.",
                ge=1,
                le=SQLITE_MAX_INT,
                strict=True,
            ),
        ],
        observation: Annotated[
            str | None,
            Field(
                description="New note text; omit to leave unchanged.",
                max_length=MAX_OBSERVATION_LENGTH,
            ),
        ] = None,
        related_workorder_id: Annotated[
            str | None,
            Field(
                description="New related workorder; omit or null to leave unchanged.",
                min_length=3,
                max_length=MAX_WORKORDER_ID_LENGTH,
            ),
        ] = None,
        clear_related_workorder: Annotated[
            bool,
            Field(
                description="Set true to remove the existing related-workorder link.",
            ),
        ] = False,
    ) -> ObservationResult:
        """Edit an observation's text or related-workorder link.

        Set clear_related_workorder=true to remove the link. Omitting
        related_workorder_id leaves it unchanged.
        """

        if clear_related_workorder and related_workorder_id is not None:
            raise ToolError(
                "Provide related_workorder_id or set clear_related_workorder=true, not both."
            )

        relation: object
        if clear_related_workorder:
            relation = None
        elif related_workorder_id is not None:
            relation = related_workorder_id
        else:
            relation = UNSET

        return _observation(
            observations.update_observation(
                observation_id,
                observation=observation,
                related_workorder_id=relation,
            )
        )

    @server.tool(
        name="listObservations",
        title="List Workorder Observations",
        annotations=READ_ONLY,
    )
    @_tool_errors
    def list_observations(
        workorder_id: Annotated[
            str,
            Field(
                description="Public workorder ID such as C-4.",
                min_length=3,
                max_length=MAX_WORKORDER_ID_LENGTH,
            ),
        ],
        limit: Annotated[
            int,
            Field(
                description="Maximum observations to return.",
                ge=1,
                strict=True,
                le=MAX_OBSERVATION_PAGE_SIZE,
            ),
        ] = DEFAULT_OBSERVATION_PAGE_SIZE,
        offset: Annotated[
            int,
            Field(
                description="Number of observations to skip.",
                ge=0,
                le=SQLITE_MAX_INT,
                strict=True,
            ),
        ] = 0,
    ) -> ObservationPageResult:
        """List a workorder's observations chronologically.

        Fetch only when cross-workorder context is needed.
        """

        return _observation_page(
            observations.list_observations(
                workorder_id,
                limit=limit,
                offset=offset,
            )
        )


def _tool_errors(function: Callable[..., Any]) -> Callable[..., Any]:
    """Translate expected domain errors into MCP tool errors."""

    @wraps(function)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return function(*args, **kwargs)
        except WorkorderError as exc:
            raise ToolError(str(exc)) from exc
        except sqlite3.Error as exc:
            raise ToolError(f"Database operation failed: {exc}") from exc

    return wrapper


def _group_summary(group: Group) -> GroupSummaryResult:
    return GroupSummaryResult(
        name=group.name,
        shorthand=group.shorthand,
        brief=group.brief,
        has_description=bool(group.description),
    )


def _group_page(page: GroupPage) -> GroupPageResult:
    return GroupPageResult(
        items=[_group_summary(group) for group in page.items],
        total=page.total,
        count=page.count,
        offset=page.offset,
        has_more=page.has_more,
        next_offset=page.next_offset,
    )


def _workorder_summary(workorder: WorkorderSummary) -> WorkorderSummaryResult:
    return WorkorderSummaryResult(
        workorder_id=workorder.public_id,
        group_name=workorder.group_name,
        group_shorthand=workorder.group_shorthand,
        title=workorder.title,
        brief=workorder.brief,
        kind=workorder.kind,
        status=workorder.status,
        updated_at=workorder.updated_at,
        observation_count=workorder.observation_count,
    )


def _workorder(workorder: Workorder) -> WorkorderResult:
    return WorkorderResult(
        workorder_id=workorder.public_id,
        group_name=workorder.group_name,
        group_shorthand=workorder.group_shorthand,
        title=workorder.title,
        brief=workorder.brief,
        description=workorder.description,
        kind=workorder.kind,
        status=workorder.status,
        created_at=workorder.created_at,
        updated_at=workorder.updated_at,
        observation_count=workorder.observation_count,
    )


def _workorder_page(page: WorkorderPage) -> WorkorderPageResult:
    return WorkorderPageResult(
        items=[_workorder_summary(item) for item in page.items],
        total=page.total,
        count=page.count,
        offset=page.offset,
        has_more=page.has_more,
        next_offset=page.next_offset,
    )


def _history_page(page: HistoryPage) -> HistoryPageResult:
    return HistoryPageResult(
        items=[
            HistoryEntryResult(
                sequence=entry.sequence,
                action=entry.action,
                changes=entry.changes,
                created_at=entry.created_at,
            )
            for entry in page.items
        ],
        total=page.total,
        count=page.count,
        offset=page.offset,
        has_more=page.has_more,
        next_offset=page.next_offset,
    )


def _observation(observation: Observation) -> ObservationResult:
    return ObservationResult(
        observation_id=observation.id,
        workorder_id=observation.workorder_id,
        related_workorder_id=observation.related_workorder_id,
        observation=observation.observation,
        created_at=observation.created_at,
        updated_at=observation.updated_at,
    )


def _observation_page(page: ObservationPage) -> ObservationPageResult:
    return ObservationPageResult(
        items=[_observation(item) for item in page.items],
        total=page.total,
        count=page.count,
        offset=page.offset,
        has_more=page.has_more,
        next_offset=page.next_offset,
    )


if __name__ == "__main__":
    main()
