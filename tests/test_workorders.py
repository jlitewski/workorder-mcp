from __future__ import annotations

from pathlib import Path

import pytest

from workorder_mcp.db import Database
from workorder_mcp.errors import NotFoundError, ValidationError
from workorder_mcp.groups import GroupRepository
from workorder_mcp.models import WorkorderKind, WorkorderStatus
from workorder_mcp.workorders import WorkorderRepository


class CounterClock:
    def __init__(self) -> None:
        self.value = 0

    def __call__(self) -> str:
        self.value += 1
        return f"2026-12-02T12:00:00.{self.value:03d}Z"


@pytest.fixture
def repositories(
    tmp_path: Path,
) -> tuple[GroupRepository, WorkorderRepository, CounterClock]:
    database = Database(tmp_path / "project" / ".agents" / "workorders.sqlite")
    database.initialize()
    groups = GroupRepository(
        database,
        clock=lambda: "2026-12-02T11:00:00.000Z",
    )
    clock = CounterClock()
    workorders = WorkorderRepository(database, clock=clock)
    return groups, workorders, clock


def test_create_workorder_allocates_sequential_ids(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")

    first = workorders.create_workorder("Backend", "First task", "First brief")
    second = workorders.create_workorder("a", "Second task", "Second brief")

    assert first.public_id == "A-1"
    assert second.public_id == "A-2"
    assert first.group_name == "Backend"
    assert first.group_shorthand == "A"
    assert first.kind is WorkorderKind.TASK
    assert first.status is WorkorderStatus.OPEN
    assert first.description == ""
    assert first.observation_count == 0


def test_workorder_numbering_is_per_group(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    groups.create_group("Frontend", "Frontend work")

    assert workorders.create_workorder("A", "Backend task", "Brief").public_id == "A-1"
    assert workorders.create_workorder("Frontend", "Frontend task", "Brief").public_id == "B-1"
    assert workorders.create_workorder("Backend", "Another task", "Brief").public_id == "A-2"


def test_create_workorder_trims_and_stores_description(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")

    workorder = workorders.create_workorder(
        "  Backend  ",
        "  Fix login  ",
        "  Login fails  ",
        "  Longer context  ",
        kind="bug",
        status="in_progress",
    )

    assert workorder.title == "Fix login"
    assert workorder.brief == "Login fails"
    assert workorder.description == "Longer context"
    assert workorder.kind is WorkorderKind.BUG
    assert workorder.status is WorkorderStatus.IN_PROGRESS


def test_create_workorder_requires_existing_group(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    _, workorders, _ = repositories

    with pytest.raises(NotFoundError, match="Group 'Missing' was not found"):
        workorders.create_workorder("Missing", "Title", "Brief")


@pytest.mark.parametrize("kind", ["invalid", "FEATURE"])
def test_create_workorder_rejects_invalid_kind(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
    kind: str,
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")

    with pytest.raises(ValidationError, match="kind must be one of"):
        workorders.create_workorder("Backend", "Title", "Brief", kind=kind)


def test_get_workorder_is_case_insensitive(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    workorders.create_workorder("Backend", "Title", "Brief")

    assert workorders.get_workorder("a-1").title == "Title"


def test_get_unknown_workorder_raises_not_found(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    _, workorders, _ = repositories

    with pytest.raises(NotFoundError, match="A-9"):
        workorders.get_workorder("A-9")


@pytest.mark.parametrize(
    "workorder_id",
    ["", "A", "A-0", "A-01", "1-A", "A1", "A-" + "9" * 100],
)
def test_invalid_workorder_id_is_rejected(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
    workorder_id: str,
) -> None:
    _, workorders, _ = repositories

    with pytest.raises(ValidationError, match="Invalid workorder ID"):
        workorders.get_workorder(workorder_id)


def test_list_workorders_filters_and_orders_by_activity(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    groups.create_group("Frontend", "Frontend work")
    first = workorders.create_workorder("Backend", "Open bug", "Brief", kind="bug")
    second = workorders.create_workorder(
        "Backend",
        "Active feature",
        "Brief",
        kind="feature",
        status="in_progress",
    )
    third = workorders.create_workorder("Frontend", "Finished bug", "Brief", kind="bug")
    workorders.update_workorder(third.public_id, status="done")

    assert [item.public_id for item in workorders.list_workorders().items] == [
        third.public_id,
        second.public_id,
        first.public_id,
    ]
    assert [item.public_id for item in workorders.list_workorders(group="backend").items] == [
        second.public_id,
        first.public_id,
    ]
    assert [item.public_id for item in workorders.list_workorders(status="in_progress").items] == [
        second.public_id
    ]
    assert [item.public_id for item in workorders.list_workorders(kind="bug").items] == [
        third.public_id,
        first.public_id,
    ]


def test_list_workorders_paginates(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    for number in range(1, 4):
        workorders.create_workorder("Backend", f"Task {number}", "Brief")

    first_page = workorders.list_workorders(limit=2)
    second_page = workorders.list_workorders(limit=2, offset=2)

    assert [item.public_id for item in first_page.items] == ["A-3", "A-2"]
    assert first_page.has_more is True
    assert first_page.next_offset == 2
    assert [item.public_id for item in second_page.items] == ["A-1"]
    assert second_page.has_more is False
    assert second_page.next_offset is None


def test_list_workorders_unknown_group_raises(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    _, workorders, _ = repositories

    with pytest.raises(NotFoundError, match="Group 'Missing' was not found"):
        workorders.list_workorders(group="Missing")


def test_update_workorder_records_history(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    workorder = workorders.create_workorder("Backend", "Title", "Brief")

    updated = workorders.update_workorder(
        workorder.public_id,
        title="Updated title",
        brief="Updated brief",
        description="New context",
        kind="bug",
        status="in_progress",
    )

    assert updated.title == "Updated title"
    assert updated.brief == "Updated brief"
    assert updated.description == "New context"
    assert updated.kind is WorkorderKind.BUG
    assert updated.status is WorkorderStatus.IN_PROGRESS
    assert updated.updated_at > workorder.updated_at

    history = workorders.get_workorder_history(workorder.public_id)
    assert history.total == 2
    assert [entry.action for entry in history.items] == ["updated", "created"]
    assert history.items[0].changes == {
        "title": {"from": "Title", "to": "Updated title"},
        "brief": {"from": "Brief", "to": "Updated brief"},
        "description": {"from": "", "to": "New context"},
        "kind": {"from": "task", "to": "bug"},
        "status": {"from": "open", "to": "in_progress"},
    }


def test_update_workorder_only_records_changed_fields(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    workorder = workorders.create_workorder("Backend", "Title", "Brief")

    workorders.update_workorder(workorder.public_id, status="blocked")

    history = workorders.get_workorder_history(workorder.public_id)
    assert history.items[0].changes == {"status": {"from": "open", "to": "blocked"}}


def test_update_workorder_noop_does_not_add_history(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    workorder = workorders.create_workorder("Backend", "Title", "Brief")

    workorders.update_workorder(workorder.public_id, title="Title")
    history = workorders.get_workorder_history(workorder.public_id)

    assert history.total == 1
    assert history.items[0].action == "created"


def test_update_workorder_can_clear_description(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    workorder = workorders.create_workorder(
        "Backend",
        "Title",
        "Brief",
        description="Context",
    )

    updated = workorders.update_workorder(workorder.public_id, description="")

    assert updated.description == ""
    assert workorders.get_workorder_history(workorder.public_id).items[0].changes == {
        "description": {"from": "Context", "to": ""}
    }


def test_update_unknown_workorder_raises(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    _, workorders, _ = repositories

    with pytest.raises(NotFoundError, match="A-1"):
        workorders.update_workorder("A-1", title="Title")


def test_history_paginates_newest_first(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    workorder = workorders.create_workorder("Backend", "Title", "Brief")
    for status in ("in_progress", "blocked", "done"):
        workorders.update_workorder(workorder.public_id, status=status)

    first_page = workorders.get_workorder_history(workorder.public_id, limit=2)
    second_page = workorders.get_workorder_history(
        workorder.public_id,
        limit=2,
        offset=2,
    )

    assert [entry.sequence for entry in first_page.items] == [4, 3]
    assert first_page.has_more is True
    assert [entry.sequence for entry in second_page.items] == [2, 1]
    assert second_page.has_more is False


def test_created_history_contains_initial_values(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    workorder = workorders.create_workorder("Backend", "Title", "Brief")
    workorder = workorders.update_workorder(workorder.public_id)

    created = workorders.get_workorder_history(workorder.public_id).items[0]

    assert created.action == "created"
    assert created.changes["title"] == {"from": None, "to": "Title"}
    assert created.changes["status"] == {"from": None, "to": "open"}


def test_observation_count_is_included(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    workorder = workorders.create_workorder("Backend", "Title", "Brief")

    assert workorder.observation_count == 0


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("title", ""),
        ("brief", ""),
        ("title", "x" * 201),
    ],
)
def test_update_workorder_rejects_invalid_text(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
    field: str,
    value: str,
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    workorder = workorders.create_workorder("Backend", "Title", "Brief")

    with pytest.raises(ValidationError):
        workorders.update_workorder(workorder.public_id, **{field: value})


@pytest.mark.parametrize("limit", [0, 101])
def test_list_workorders_rejects_invalid_limit(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
    limit: int,
) -> None:
    _, workorders, _ = repositories

    with pytest.raises(ValidationError, match="limit"):
        workorders.list_workorders(limit=limit)


def test_list_workorders_rejects_negative_offset(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    _, workorders, _ = repositories

    with pytest.raises(ValidationError, match="offset"):
        workorders.list_workorders(offset=-1)
