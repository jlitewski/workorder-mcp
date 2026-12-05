"""Pydantic schemas exposed by MCP tools."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from workorder_mcp.models import ArchiveSource, WorkorderKind, WorkorderStatus


class GroupSummaryResult(BaseModel):
    name: str = Field(description="Group name.")
    shorthand: str = Field(description="Generated shorthand such as A or AA.")
    brief: str = Field(description="Short group brief.")
    has_description: bool = Field(description="Whether a long description is available.")
    archived_at: str | None = Field(
        description="Archive timestamp, or null when active.",
    )


class CreateGroupResult(BaseModel):
    success: bool = Field(description="Whether the group was created.")
    group: GroupSummaryResult


class GroupPageResult(BaseModel):
    items: list[GroupSummaryResult]
    total: int
    count: int
    offset: int
    has_more: bool
    next_offset: int | None


class WorkorderSummaryResult(BaseModel):
    workorder_id: str = Field(description="Public ID such as A-1.")
    group_name: str
    group_shorthand: str
    title: str
    brief: str
    kind: WorkorderKind
    status: WorkorderStatus
    priority: int | None
    updated_at: str
    closed_at: str | None
    archived_at: str | None = Field(
        description="Effective archive timestamp, or null when visible.",
    )
    archived_by: ArchiveSource | None = Field(
        description="What hides this workorder: 'workorder' or 'group'.",
    )
    group_archived_at: str | None = Field(
        description="Archive timestamp of the containing group, if any.",
    )
    observation_count: int
    tags: list[str]


class WorkorderInput(BaseModel):
    title: str = Field(
        description="Short workorder title.",
        min_length=1,
        max_length=200,
    )
    brief: str = Field(
        description="Short task summary.",
        min_length=1,
        max_length=500,
    )
    description: str | None = Field(
        default=None,
        description="Optional long task details.",
        max_length=100_000,
    )
    kind: WorkorderKind = Field(
        default=WorkorderKind.TASK,
        description="Workorder category.",
    )
    status: WorkorderStatus = Field(
        default=WorkorderStatus.OPEN,
        description="Initial lifecycle state.",
    )
    priority: int | None = Field(
        default=None,
        description="Optional scheduling priority; lower values sort first.",
        ge=0,
    )
    blocked_by: list[str] = Field(
        default_factory=list,
        description=(
            "Existing workorders that must finish before this one; cycles are rejected."
        ),
    )
    relates_to: list[str] = Field(
        default_factory=list,
        description="Existing workorders with a non-blocking relation.",
    )
    tags: list[str] = Field(
        default_factory=list,
        description="Cross-cutting labels such as docs, hook, or ctest.",
    )


class WorkorderLinkResult(BaseModel):
    workorder_id: str = Field(description="Public ID of the linked workorder.")
    status: WorkorderStatus


class WorkorderLinksResult(BaseModel):
    blocks: list[WorkorderLinkResult] = Field(
        description="Workorders that this one blocks.",
    )
    blocked_by: list[WorkorderLinkResult] = Field(
        description="Workorders that block this one.",
    )
    relates: list[WorkorderLinkResult] = Field(
        description="Workorders with a non-blocking relation.",
    )
    is_blocked: bool = Field(
        description=(
            "Whether this workorder has status 'blocked' or an open blocked_by "
            "workorder. Closed workorders always report false."
        ),
    )


class WorkorderResult(BaseModel):
    workorder_id: str = Field(description="Public ID such as A-1.")
    group_name: str
    group_shorthand: str
    title: str
    brief: str
    description: str
    kind: WorkorderKind
    status: WorkorderStatus
    priority: int | None
    created_at: str
    updated_at: str
    closed_at: str | None
    archived_at: str | None = Field(
        description="Effective archive timestamp, or null when visible.",
    )
    archived_by: ArchiveSource | None = Field(
        description="What hides this workorder: 'workorder' or 'group'.",
    )
    group_archived_at: str | None = Field(
        description="Archive timestamp of the containing group, if any.",
    )
    observation_count: int
    tags: list[str]
    links: WorkorderLinksResult


class WorkorderBatchResult(BaseModel):
    items: list[WorkorderSummaryResult] = Field(
        description="Created workorders in input order.",
    )
    count: int = Field(description="Number of workorders created.")


class WorkorderPageResult(BaseModel):
    items: list[WorkorderSummaryResult]
    total: int
    count: int
    offset: int
    has_more: bool
    next_offset: int | None


class HistoryEntryResult(BaseModel):
    sequence: int
    action: str
    changes: dict[str, Any]
    created_at: str


class HistoryPageResult(BaseModel):
    items: list[HistoryEntryResult]
    total: int
    count: int
    offset: int
    has_more: bool
    next_offset: int | None


class ObservationResult(BaseModel):
    observation_id: int
    workorder_id: str
    related_workorder_id: str | None
    observation: str
    created_at: str
    updated_at: str


class ObservationPageResult(BaseModel):
    items: list[ObservationResult]
    total: int
    count: int
    offset: int
    has_more: bool
    next_offset: int | None
