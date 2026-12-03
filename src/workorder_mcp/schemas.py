"""Pydantic schemas exposed by MCP tools."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from workorder_mcp.models import WorkorderKind, WorkorderStatus


class GroupSummaryResult(BaseModel):
    name: str = Field(description="Group name.")
    shorthand: str = Field(description="Generated shorthand such as A or AA.")
    brief: str = Field(description="Short group brief.")
    has_description: bool = Field(description="Whether a long description is available.")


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
    updated_at: str
    observation_count: int


class WorkorderResult(BaseModel):
    workorder_id: str = Field(description="Public ID such as A-1.")
    group_name: str
    group_shorthand: str
    title: str
    brief: str
    description: str
    kind: WorkorderKind
    status: WorkorderStatus
    created_at: str
    updated_at: str
    observation_count: int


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
