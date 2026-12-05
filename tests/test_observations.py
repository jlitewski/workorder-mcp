from __future__ import annotations

from pathlib import Path

import pytest

from workorder_mcp.db import Database
from workorder_mcp.errors import ConflictError, NotFoundError, ValidationError
from workorder_mcp.groups import GroupRepository
from workorder_mcp.observations import MAX_OBSERVATION_LENGTH, ObservationRepository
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
) -> tuple[GroupRepository, WorkorderRepository, ObservationRepository, CounterClock]:
    database = Database(tmp_path / "project" / ".agents" / "workorders.sqlite")
    database.initialize()
    groups = GroupRepository(
        database,
        clock=lambda: "2026-12-02T11:00:00.000Z",
    )
    clock = CounterClock()
    workorders = WorkorderRepository(database, clock=clock)
    observations = ObservationRepository(database, clock=clock)
    return groups, workorders, observations, clock


def make_workorders(
    groups: GroupRepository,
    workorders: WorkorderRepository,
) -> tuple[str, str]:
    groups.create_group("Backend", "Backend work")
    groups.create_group("Frontend", "Frontend work")
    first = workorders.create_workorder("Backend", "Backend task", "Brief")
    second = workorders.create_workorder("Frontend", "Frontend task", "Brief")
    return first.public_id, second.public_id


def test_observation_writes_are_rejected_for_archived_workorders(
    repositories: tuple[
        GroupRepository,
        WorkorderRepository,
        ObservationRepository,
        CounterClock,
    ],
) -> None:
    groups, workorders, observations, _ = repositories
    groups.create_group("Backend", "Backend work")
    workorder = workorders.create_workorder("Backend", "Task", "Brief")
    observation = observations.add_observation(workorder.public_id, "Original context")
    workorders.set_workorder_archived(workorder.public_id, True)

    with pytest.raises(ConflictError, match="Workorder 'A-1' is archived"):
        observations.add_observation(workorder.public_id, "New context")
    with pytest.raises(ConflictError, match="Workorder 'A-1' is archived"):
        observations.update_observation(observation.id, observation="Changed")
    assert observations.list_observations(workorder.public_id).total == 1

    workorders.set_workorder_archived(workorder.public_id, False)
    assert (
        observations.update_observation(observation.id, observation="Changed").observation
        == "Changed"
    )


def test_observation_writes_are_rejected_for_archived_groups(
    repositories: tuple[
        GroupRepository,
        WorkorderRepository,
        ObservationRepository,
        CounterClock,
    ],
) -> None:
    groups, workorders, observations, _ = repositories
    groups.create_group("Backend", "Backend work")
    workorder = workorders.create_workorder("Backend", "Task", "Brief")
    observation = observations.add_observation(workorder.public_id, "Original context")
    groups.set_group_archived("Backend", True)

    with pytest.raises(ConflictError, match="Group 'Backend' is archived"):
        observations.add_observation(workorder.public_id, "New context")
    with pytest.raises(ConflictError, match="Group 'Backend' is archived"):
        observations.update_observation(observation.id, observation="Changed")

    groups.set_group_archived("Backend", False)
    assert observations.list_observations(workorder.public_id).total == 1


def test_add_observation_with_related_workorder(
    repositories: tuple[GroupRepository, WorkorderRepository, ObservationRepository, CounterClock],
) -> None:
    groups, workorders, observations, _ = repositories
    first_id, second_id = make_workorders(groups, workorders)

    observation = observations.add_observation(
        first_id,
        "Reuse the parser helper.",
        related_workorder_id=second_id,
    )

    assert observation.id == 1
    assert observation.workorder_id == first_id
    assert observation.related_workorder_id == second_id
    assert observation.observation == "Reuse the parser helper."
    assert observation.created_at == observation.updated_at


def test_add_observation_without_related_workorder(
    repositories: tuple[GroupRepository, WorkorderRepository, ObservationRepository, CounterClock],
) -> None:
    groups, workorders, observations, _ = repositories
    first_id, _ = make_workorders(groups, workorders)

    observation = observations.add_observation(first_id, "Standalone note")

    assert observation.related_workorder_id is None


def test_add_observation_updates_workorder_activity(
    repositories: tuple[GroupRepository, WorkorderRepository, ObservationRepository, CounterClock],
) -> None:
    groups, workorders, observations, _ = repositories
    first_id, _ = make_workorders(groups, workorders)
    before = workorders.get_workorder(first_id)

    observations.add_observation(first_id, "New context")
    after = workorders.get_workorder(first_id)

    assert after.updated_at > before.updated_at


def test_add_observation_updates_observation_count(
    repositories: tuple[GroupRepository, WorkorderRepository, ObservationRepository, CounterClock],
) -> None:
    groups, workorders, observations, _ = repositories
    first_id, _ = make_workorders(groups, workorders)

    observations.add_observation(first_id, "Context")

    assert workorders.get_workorder(first_id).observation_count == 1
    summary = workorders.list_workorders(group="Backend").items[0]
    assert summary.observation_count == 1


def test_add_observation_unknown_workorder_raises(
    repositories: tuple[GroupRepository, WorkorderRepository, ObservationRepository, CounterClock],
) -> None:
    _, _, observations, _ = repositories

    with pytest.raises(NotFoundError, match="Workorder 'A-1' was not found"):
        observations.add_observation("A-1", "Context")


def test_add_observation_unknown_related_workorder_raises(
    repositories: tuple[GroupRepository, WorkorderRepository, ObservationRepository, CounterClock],
) -> None:
    groups, workorders, observations, _ = repositories
    first_id, _ = make_workorders(groups, workorders)

    with pytest.raises(NotFoundError, match="Related workorder 'B-9' was not found"):
        observations.add_observation(first_id, "Context", related_workorder_id="B-9")


def test_add_observation_self_link_is_rejected(
    repositories: tuple[GroupRepository, WorkorderRepository, ObservationRepository, CounterClock],
) -> None:
    groups, workorders, observations, _ = repositories
    first_id, _ = make_workorders(groups, workorders)

    with pytest.raises(ValidationError, match="cannot reference its own"):
        observations.add_observation(first_id, "Context", related_workorder_id=first_id)


@pytest.mark.parametrize("text", ["", "   ", "x" * (MAX_OBSERVATION_LENGTH + 1)])
def test_add_observation_rejects_invalid_text(
    repositories: tuple[GroupRepository, WorkorderRepository, ObservationRepository, CounterClock],
    text: str,
) -> None:
    groups, workorders, observations, _ = repositories
    first_id, _ = make_workorders(groups, workorders)

    with pytest.raises(ValidationError):
        observations.add_observation(first_id, text)


def test_list_observations_is_chronological_and_paginated(
    repositories: tuple[GroupRepository, WorkorderRepository, ObservationRepository, CounterClock],
) -> None:
    groups, workorders, observations, _ = repositories
    first_id, _ = make_workorders(groups, workorders)
    for text in ("First", "Second", "Third"):
        observations.add_observation(first_id, text)

    first_page = observations.list_observations(first_id, limit=2)
    second_page = observations.list_observations(first_id, limit=2, offset=2)

    assert [item.observation for item in first_page.items] == ["First", "Second"]
    assert first_page.has_more is True
    assert first_page.next_offset == 2
    assert [item.observation for item in second_page.items] == ["Third"]
    assert second_page.has_more is False


def test_list_observations_unknown_workorder_raises(
    repositories: tuple[GroupRepository, WorkorderRepository, ObservationRepository, CounterClock],
) -> None:
    _, _, observations, _ = repositories

    with pytest.raises(NotFoundError, match="Workorder 'A-1' was not found"):
        observations.list_observations("A-1")


@pytest.mark.parametrize("limit", [0, 101])
def test_list_observations_rejects_invalid_limit(
    repositories: tuple[GroupRepository, WorkorderRepository, ObservationRepository, CounterClock],
    limit: int,
) -> None:
    _, _, observations, _ = repositories

    with pytest.raises(ValidationError, match="limit"):
        observations.list_observations("A-1", limit=limit)


def test_update_observation_text(
    repositories: tuple[GroupRepository, WorkorderRepository, ObservationRepository, CounterClock],
) -> None:
    groups, workorders, observations, _ = repositories
    first_id, _ = make_workorders(groups, workorders)
    observation = observations.add_observation(first_id, "Original")

    updated = observations.update_observation(
        observation.id,
        observation="Updated",
    )

    assert updated.observation == "Updated"
    assert updated.related_workorder_id is None
    assert updated.updated_at > observation.updated_at
    history = workorders.get_workorder_history(first_id)
    assert history.items[0].action == "observation_updated"
    assert history.items[0].changes == {
        "observation_id": observation.id,
        "fields": ["observation"],
    }


def test_update_observation_related_link_and_clear(
    repositories: tuple[GroupRepository, WorkorderRepository, ObservationRepository, CounterClock],
) -> None:
    groups, workorders, observations, _ = repositories
    first_id, second_id = make_workorders(groups, workorders)
    observation = observations.add_observation(first_id, "Context")

    linked = observations.update_observation(
        observation.id,
        related_workorder_id=second_id,
    )
    cleared = observations.update_observation(
        observation.id,
        related_workorder_id=None,
    )

    assert linked.related_workorder_id == second_id
    assert cleared.related_workorder_id is None


def test_update_observation_only_link_does_not_change_text(
    repositories: tuple[GroupRepository, WorkorderRepository, ObservationRepository, CounterClock],
) -> None:
    groups, workorders, observations, _ = repositories
    first_id, second_id = make_workorders(groups, workorders)
    observation = observations.add_observation(first_id, "Original")

    updated = observations.update_observation(
        observation.id,
        related_workorder_id=second_id,
    )

    assert updated.observation == "Original"
    assert updated.related_workorder_id == second_id


def test_update_observation_noop_does_not_add_history(
    repositories: tuple[GroupRepository, WorkorderRepository, ObservationRepository, CounterClock],
) -> None:
    groups, workorders, observations, _ = repositories
    first_id, _ = make_workorders(groups, workorders)
    observation = observations.add_observation(first_id, "Original")
    before = workorders.get_workorder(first_id)
    history_before = workorders.get_workorder_history(first_id).total

    updated = observations.update_observation(
        observation.id,
        observation="Original",
    )
    after = workorders.get_workorder(first_id)

    assert updated.updated_at == observation.updated_at
    assert after.updated_at == before.updated_at
    assert workorders.get_workorder_history(first_id).total == history_before


def test_update_observation_self_link_is_rejected(
    repositories: tuple[GroupRepository, WorkorderRepository, ObservationRepository, CounterClock],
) -> None:
    groups, workorders, observations, _ = repositories
    first_id, _ = make_workorders(groups, workorders)
    observation = observations.add_observation(first_id, "Context")

    with pytest.raises(ValidationError, match="cannot reference its own"):
        observations.update_observation(
            observation.id,
            related_workorder_id=first_id,
        )


def test_update_observation_unknown_related_workorder_raises(
    repositories: tuple[GroupRepository, WorkorderRepository, ObservationRepository, CounterClock],
) -> None:
    groups, workorders, observations, _ = repositories
    first_id, _ = make_workorders(groups, workorders)
    observation = observations.add_observation(first_id, "Context")

    with pytest.raises(NotFoundError, match="Related workorder 'B-9' was not found"):
        observations.update_observation(
            observation.id,
            related_workorder_id="B-9",
        )


def test_update_unknown_observation_raises(
    repositories: tuple[GroupRepository, WorkorderRepository, ObservationRepository, CounterClock],
) -> None:
    _, _, observations, _ = repositories

    with pytest.raises(NotFoundError, match="Observation '99' was not found"):
        observations.update_observation(99, observation="Context")


@pytest.mark.parametrize("observation_id", [0, -1, True, 2**63])
def test_update_observation_rejects_invalid_id(
    repositories: tuple[GroupRepository, WorkorderRepository, ObservationRepository, CounterClock],
    observation_id: object,
) -> None:
    _, _, observations, _ = repositories

    with pytest.raises(ValidationError, match="SQLite integer"):
        observations.update_observation(
            observation_id,  # type: ignore[arg-type]
            observation="Context",
        )


def test_observation_ids_are_global(
    repositories: tuple[GroupRepository, WorkorderRepository, ObservationRepository, CounterClock],
) -> None:
    groups, workorders, observations, _ = repositories
    first_id, second_id = make_workorders(groups, workorders)

    first = observations.add_observation(first_id, "First")
    second = observations.add_observation(second_id, "Second")
    third = observations.add_observation(first_id, "Third")

    assert [first.id, second.id, third.id] == [1, 2, 3]


def test_observation_history_does_not_duplicate_text(
    repositories: tuple[GroupRepository, WorkorderRepository, ObservationRepository, CounterClock],
) -> None:
    groups, workorders, observations, _ = repositories
    first_id, _ = make_workorders(groups, workorders)
    observation = observations.add_observation(first_id, "Sensitive-ish note")

    history = workorders.get_workorder_history(first_id)
    event = history.items[0]

    assert event.action == "observation_added"
    assert event.changes == {"observation_id": observation.id}
    assert "Sensitive-ish note" not in str(event.changes)
