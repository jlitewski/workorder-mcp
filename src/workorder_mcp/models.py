"""Storage models returned by workorder repositories."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class WorkorderKind(StrEnum):
    """Supported workorder categories."""

    FEATURE = "feature"
    BUG = "bug"
    TASK = "task"
    CHORE = "chore"


class WorkorderStatus(StrEnum):
    """Supported workorder lifecycle states."""

    OPEN = "open"
    IN_PROGRESS = "in_progress"
    BLOCKED = "blocked"
    DONE = "done"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class Group:
    """A named group of workorders."""

    id: int
    name: str
    shorthand: str
    brief: str
    description: str
    created_at: str


@dataclass(frozen=True, slots=True)
class GroupPage:
    """A page of groups."""

    items: tuple[Group, ...]
    total: int
    offset: int
    has_more: bool
    next_offset: int | None

    @property
    def count(self) -> int:
        return len(self.items)


@dataclass(frozen=True, slots=True)
class WorkorderSummary:
    """A compact workorder representation for lists."""

    public_id: str
    group_name: str
    group_shorthand: str
    title: str
    brief: str
    kind: WorkorderKind
    status: WorkorderStatus
    updated_at: str
    observation_count: int


@dataclass(frozen=True, slots=True)
class Workorder:
    """A complete workorder."""

    public_id: str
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


@dataclass(frozen=True, slots=True)
class WorkorderPage:
    """A page of workorder summaries."""

    items: tuple[WorkorderSummary, ...]
    total: int
    offset: int
    has_more: bool
    next_offset: int | None

    @property
    def count(self) -> int:
        return len(self.items)


@dataclass(frozen=True, slots=True)
class HistoryEntry:
    """One append-only workorder history event."""

    sequence: int
    action: str
    changes: dict[str, Any]
    created_at: str


@dataclass(frozen=True, slots=True)
class HistoryPage:
    """A page of workorder history entries."""

    items: tuple[HistoryEntry, ...]
    total: int
    offset: int
    has_more: bool
    next_offset: int | None

    @property
    def count(self) -> int:
        return len(self.items)


@dataclass(frozen=True, slots=True)
class Observation:
    """A durable note attached to a workorder."""

    id: int
    workorder_id: str
    related_workorder_id: str | None
    observation: str
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class ObservationPage:
    """A page of workorder observations."""

    items: tuple[Observation, ...]
    total: int
    offset: int
    has_more: bool
    next_offset: int | None

    @property
    def count(self) -> int:
        return len(self.items)
