from __future__ import annotations

import json
from pathlib import Path

import pytest

from workorder_mcp.db import Database
from workorder_mcp.errors import ConflictError, NotFoundError, ValidationError
from workorder_mcp.groups import GroupRepository
from workorder_mcp.models import (
    ArchiveSource,
    WorkorderKind,
    WorkorderLink,
    WorkorderLinks,
    WorkorderStatus,
)
from workorder_mcp.workorders import (
    MAX_WORKORDER_BATCH_SIZE,
    WorkorderDraft,
    WorkorderRepository,
)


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


def test_create_workorders_allocates_contiguous_ids_in_input_order(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")

    created = workorders.create_workorders(
        "Backend",
        [WorkorderDraft(title=f"Task {number}", brief="Brief") for number in range(1, 4)],
    )

    assert [workorder.public_id for workorder in created] == ["A-1", "A-2", "A-3"]
    assert [workorder.title for workorder in created] == ["Task 1", "Task 2", "Task 3"]
    assert workorders.create_workorder("Backend", "Task 4", "Brief").public_id == "A-4"


def test_create_workorders_applies_priority_tags_and_links(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    blocker = workorders.create_workorder("Backend", "Blocker", "Brief")

    created = workorders.create_workorders(
        "Backend",
        [
            WorkorderDraft(title="First", brief="Brief", priority=2, tags=("Docs",)),
            WorkorderDraft(
                title="Second",
                brief="Brief",
                blocked_by=(blocker.public_id,),
                relates_to=(blocker.public_id,),
            ),
        ],
    )

    assert created[0].priority == 2
    assert created[0].tags == ("docs",)
    assert [link.workorder_id for link in created[1].links.blocked_by] == ["A-1"]
    assert [link.workorder_id for link in created[1].links.relates] == ["A-1"]


def test_create_workorders_rejects_empty_batch(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")

    with pytest.raises(ValidationError, match="at least one"):
        workorders.create_workorders("Backend", [])


def test_create_workorders_rejects_oversized_batch(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    drafts = [
        WorkorderDraft(title=f"Task {number}", brief="Brief")
        for number in range(MAX_WORKORDER_BATCH_SIZE + 1)
    ]

    with pytest.raises(ValidationError, match="at most"):
        workorders.create_workorders("Backend", drafts)


def test_create_workorders_is_all_or_nothing_and_consumes_no_numbers(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")

    with pytest.raises(ValidationError, match=r"items\[1\]\.kind"):
        workorders.create_workorders(
            "Backend",
            [
                WorkorderDraft(title="Valid", brief="Brief"),
                WorkorderDraft(title="Invalid", brief="Brief", kind="nonsense"),
            ],
        )

    assert workorders.list_workorders().total == 0
    assert workorders.create_workorder("Backend", "First real task", "Brief").public_id == "A-1"


def test_create_workorders_allows_duplicate_entries(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    duplicate = WorkorderDraft(title="Same task", brief="Same brief")

    created = workorders.create_workorders("Backend", [duplicate, duplicate])

    assert [workorder.public_id for workorder in created] == ["A-1", "A-2"]
    assert [workorder.title for workorder in created] == ["Same task", "Same task"]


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


def test_priority_is_stored_and_returned(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")

    first = workorders.create_workorder("Backend", "First", "Brief", priority=2)
    second = workorders.create_workorder("Backend", "Second", "Brief", priority=0)

    assert first.priority == 2
    assert second.priority == 0
    assert [item.priority for item in workorders.list_workorders(sort="id").items] == [2, 0]


def test_update_priority_and_clear_it(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    workorder = workorders.create_workorder("Backend", "Title", "Brief", priority=3)

    updated = workorders.update_workorder(workorder.public_id, priority=1)
    cleared = workorders.update_workorder(workorder.public_id, priority=None)

    assert updated.priority == 1
    assert cleared.priority is None
    history = workorders.get_workorder_history(workorder.public_id)
    assert history.items[0].changes == {"priority": {"from": 1, "to": None}}
    assert history.items[1].changes == {"priority": {"from": 3, "to": 1}}


def test_update_workorder_omitted_priority_is_unchanged(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    workorder = workorders.create_workorder("Backend", "Title", "Brief", priority=3)

    updated = workorders.update_workorder(workorder.public_id, title="New title")

    assert updated.priority == 3
    assert "priority" not in workorders.get_workorder_history(workorder.public_id).items[0].changes


def test_list_workorders_sorts_by_priority_then_id_with_nulls_last(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    workorders.create_workorder("Backend", "No priority", "Brief")
    workorders.create_workorder("Backend", "Third", "Brief", priority=2)
    workorders.create_workorder("Backend", "First", "Brief", priority=1)
    workorders.create_workorder("Backend", "Also first", "Brief", priority=1)

    assert [item.public_id for item in workorders.list_workorders(sort="priority").items] == [
        "A-3",
        "A-4",
        "A-2",
        "A-1",
    ]
    assert [item.public_id for item in workorders.list_workorders(sort="id").items] == [
        "A-1",
        "A-2",
        "A-3",
        "A-4",
    ]
    assert [item.public_id for item in workorders.list_workorders(sort="updated").items] == [
        "A-4",
        "A-3",
        "A-2",
        "A-1",
    ]


@pytest.mark.parametrize("priority", [-1, True, "1"])
def test_priority_rejects_invalid_values(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
    priority: object,
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")

    with pytest.raises(ValidationError, match="priority"):
        workorders.create_workorder("Backend", "Title", "Brief", priority=priority)


def test_list_workorders_rejects_invalid_sort(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    _, workorders, _ = repositories

    with pytest.raises(ValidationError, match="sort"):
        workorders.list_workorders(sort="random")


def test_list_workorders_searches_title_brief_and_description(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    groups.create_group("Frontend", "Frontend work")
    target = workorders.create_workorder(
        "Backend",
        "Resolve stale rationale",
        "Format hook",
        "The for CI rationale is outdated.",
    )
    workorders.create_workorder("Frontend", "Unrelated", "Nothing to see")

    assert [item.public_id for item in workorders.list_workorders(query="FOR ci").items] == [
        target.public_id
    ]
    assert [item.public_id for item in workorders.list_workorders(query="stale").items] == [
        target.public_id
    ]
    assert [item.public_id for item in workorders.list_workorders(query="format").items] == [
        target.public_id
    ]
    assert workorders.list_workorders(query="%").total == 0
    assert workorders.list_workorders(query="   ").total == 2
    assert workorders.list_workorders(query="missing").total == 0


def test_list_workorders_query_combines_with_filters(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    groups.create_group("Frontend", "Frontend work")
    workorders.create_workorder("Backend", "Shared parser", "Brief", kind="bug")
    workorders.create_workorder("Frontend", "Shared parser", "Brief", kind="task")

    page = workorders.list_workorders(group="A", kind="bug", query="parser")

    assert [item.public_id for item in page.items] == ["A-1"]
    assert page.total == 1


def test_list_workorders_ranks_query_results_by_relevance(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    title_match = workorders.create_workorder("Backend", "zqx alpha keyword", "Brief one")
    brief_match = workorders.create_workorder("Backend", "Other title", "zqx alpha keyword")
    description_match = workorders.create_workorder(
        "Backend",
        "Another title",
        "Another brief",
        "zqx alpha keyword",
    )

    page = workorders.list_workorders(query="alpha keyword")

    assert [item.public_id for item in page.items] == [
        title_match.public_id,
        brief_match.public_id,
        description_match.public_id,
    ]
    assert page.total == 3


def test_list_workorders_query_ranking_can_be_overridden(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    title_match = workorders.create_workorder("Backend", "zqx alpha keyword", "Brief one")
    description_match = workorders.create_workorder(
        "Backend",
        "Other title",
        "Other brief",
        "zqx alpha keyword",
    )

    ranked = workorders.list_workorders(query="alpha keyword")
    by_activity = workorders.list_workorders(query="alpha keyword", sort="updated")
    by_id = workorders.list_workorders(query="alpha keyword", sort="id")

    assert [item.public_id for item in ranked.items] == [
        title_match.public_id,
        description_match.public_id,
    ]
    assert [item.public_id for item in by_activity.items] == [
        description_match.public_id,
        title_match.public_id,
    ]
    assert [item.public_id for item in by_id.items] == [
        title_match.public_id,
        description_match.public_id,
    ]


def test_list_workorders_short_query_keeps_substring_behavior(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    older = workorders.create_workorder("Backend", "red zebra", "Brief")
    newer = workorders.create_workorder("Backend", "Other", "Other brief", "re")

    page = workorders.list_workorders(query="re")

    assert [item.public_id for item in page.items] == [newer.public_id, older.public_id]
    with pytest.raises(ValidationError, match="at least 3 characters"):
        workorders.list_workorders(query="re", sort="relevance")


def test_list_workorders_explicit_relevance_requires_a_query(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    _, workorders, _ = repositories

    with pytest.raises(ValidationError, match="requires a query"):
        workorders.list_workorders(sort="relevance")


def test_update_workorder_refreshes_the_relevance_index(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    first = workorders.create_workorder("Backend", "alpha keyword", "Brief")
    second = workorders.create_workorder("Backend", "Other", "Brief")

    assert [item.public_id for item in workorders.list_workorders(query="alpha keyword").items] == [
        first.public_id
    ]

    workorders.update_workorder(second.public_id, title="alpha keyword")

    assert workorders.list_workorders(query="alpha keyword").items[0].public_id == second.public_id

    workorders.update_workorder(first.public_id, title="Renamed")

    assert [item.public_id for item in workorders.list_workorders(query="alpha keyword").items] == [
        second.public_id
    ]


def test_batch_created_workorders_are_searchable(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    workorders.create_workorders(
        "Backend",
        [
            WorkorderDraft(title="alpha keyword", brief="Brief"),
            WorkorderDraft(title="Unrelated", brief="Brief"),
        ],
    )

    assert [item.public_id for item in workorders.list_workorders(query="alpha keyword").items] == [
        "A-1"
    ]


def test_list_workorders_matches_terms_that_are_not_adjacent(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    target = workorders.create_workorder(
        "Backend",
        "Calibrate magnetometer",
        "Brief",
        "Recalibrate after calibration drift.",
    )
    workorders.create_workorder("Backend", "Unrelated sensor", "Brief")

    forward = workorders.list_workorders(query="magnetometer calibration")
    reverse = workorders.list_workorders(query="calibration magnetometer")

    assert [item.public_id for item in forward.items] == [target.public_id]
    assert [item.public_id for item in reverse.items] == [target.public_id]


def test_list_workorders_ignores_punctuation_at_term_edges(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    target = workorders.create_workorder(
        "Backend",
        "Calibrate magnetometer",
        "Brief",
        "Recalibrate after calibration drift.",
    )

    page = workorders.list_workorders(query="Magnetometer, calibration.")

    assert [item.public_id for item in page.items] == [target.public_id]


def test_list_workorders_matches_hyphenated_identifiers(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    target = workorders.create_workorder("Backend", "Fix magnetometer-hall drift", "Brief")

    literal = workorders.list_workorders(query="magnetometer-hall")
    split = workorders.list_workorders(query="magnetometer hall")

    assert [item.public_id for item in literal.items] == [target.public_id]
    assert [item.public_id for item in split.items] == [target.public_id]


def test_list_workorders_treats_query_syntax_as_literal_text(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    target = workorders.create_workorder(
        "Backend",
        "Calibrate magnetometer",
        "Brief",
        "Recalibrate after calibration drift.",
    )

    # Under FTS5 syntax "OR" would match as an operator; as a literal term it
    # requires the letters "or" to appear, which the target does not contain.
    assert workorders.list_workorders(query="magnetometer OR calibration").total == 0
    assert [
        item.public_id
        for item in workorders.list_workorders(query="magnetometer calibration").items
    ] == [target.public_id]


def test_list_workorders_requires_short_terms_literally(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    match = workorders.create_workorder("Backend", "Parser", "for", "CI runs nightly")
    workorders.create_workorder("Backend", "Parser", "for", "")
    workorders.create_workorder("Backend", "Circuit", "Brief", "")

    page = workorders.list_workorders(query="for ci")

    assert [item.public_id for item in page.items] == [match.public_id]


def test_list_workorders_punctuation_only_query_matches_literally(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    target = workorders.create_workorder("Backend", "Title", "Brief", "cost 100%%% overrun")
    workorders.create_workorder("Backend", "Other", "Brief", "plain text")

    page = workorders.list_workorders(query="%%%")

    assert [item.public_id for item in page.items] == [target.public_id]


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


def test_blocked_by_is_visible_from_both_workorders(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    blocker = workorders.create_workorder("Backend", "Contract decision", "Brief")
    blocked = workorders.create_workorder(
        "Backend",
        "Depends on contract",
        "Brief",
        blocked_by=[blocker.public_id],
    )

    assert [link.workorder_id for link in blocked.links.blocked_by] == ["A-1"]
    assert [link.status for link in blocked.links.blocked_by] == [WorkorderStatus.OPEN]
    assert blocked.links.is_blocked is True
    refreshed_blocker = workorders.get_workorder(blocker.public_id)
    assert [link.workorder_id for link in refreshed_blocker.links.blocks] == ["A-2"]
    assert refreshed_blocker.links.blocked_by == ()

    fetched = workorders.get_workorder("A-2")
    assert [link.workorder_id for link in fetched.links.blocked_by] == ["A-1"]


def test_completed_blocker_no_longer_blocks(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    blocker = workorders.create_workorder("Backend", "Contract decision", "Brief")
    blocked = workorders.create_workorder(
        "Backend",
        "Depends on contract",
        "Brief",
        blocked_by=[blocker.public_id],
    )

    workorders.complete_workorder(blocker.public_id)

    refreshed = workorders.get_workorder(blocked.public_id)
    assert [link.workorder_id for link in refreshed.links.blocked_by] == ["A-1"]
    assert refreshed.links.blocked_by[0].status is WorkorderStatus.DONE
    assert refreshed.links.is_blocked is False


def test_related_links_are_symmetric(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    first = workorders.create_workorder("Backend", "First", "Brief")
    second = workorders.create_workorder(
        "Backend",
        "Second",
        "Brief",
        relates_to=[first.public_id],
    )

    assert [link.workorder_id for link in second.links.relates] == ["A-1"]
    assert [
        link.workorder_id for link in workorders.get_workorder(first.public_id).links.relates
    ] == ["A-2"]

    workorders.update_workorder(second.public_id, relates_to=[])

    assert workorders.get_workorder(first.public_id).links.relates == ()
    assert workorders.get_workorder(second.public_id).links.relates == ()


def test_update_replaces_links_and_records_history(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    first = workorders.create_workorder("Backend", "First", "Brief")
    second = workorders.create_workorder("Backend", "Second", "Brief")
    target = workorders.create_workorder("Backend", "Target", "Brief")

    updated = workorders.update_workorder(
        target.public_id,
        blocked_by=[second.public_id, first.public_id],
    )
    cleared = workorders.update_workorder(target.public_id, blocked_by=[])

    assert [link.workorder_id for link in updated.links.blocked_by] == ["A-1", "A-2"]
    assert cleared.links.blocked_by == ()
    history = workorders.get_workorder_history(target.public_id)
    assert history.items[0].changes == {"blocked_by": {"from": ["A-1", "A-2"], "to": []}}
    assert history.items[1].changes["blocked_by"] == {
        "from": [],
        "to": ["A-1", "A-2"],
    }


def test_create_with_missing_link_target_is_rejected(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")

    with pytest.raises(NotFoundError, match="A-9"):
        workorders.create_workorder(
            "Backend",
            "Title",
            "Brief",
            blocked_by=["A-9"],
        )

    assert workorders.list_workorders().total == 0


def test_update_with_missing_link_target_leaves_links_unchanged(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    first = workorders.create_workorder("Backend", "First", "Brief")
    second = workorders.create_workorder("Backend", "Second", "Brief")
    target = workorders.create_workorder(
        "Backend",
        "Target",
        "Brief",
        blocked_by=[first.public_id],
    )

    with pytest.raises(NotFoundError, match="A-9"):
        workorders.update_workorder(target.public_id, blocked_by=[second.public_id, "A-9"])

    refreshed = workorders.get_workorder(target.public_id)
    assert [link.workorder_id for link in refreshed.links.blocked_by] == ["A-1"]


def test_two_workorder_blocking_cycle_is_rejected(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    first = workorders.create_workorder("Backend", "First", "Brief")
    second = workorders.create_workorder("Backend", "Second", "Brief")
    workorders.update_workorder(second.public_id, blocked_by=[first.public_id])

    with pytest.raises(ConflictError, match=r"dependency cycle \(A-1 -> A-2 -> A-1\)"):
        workorders.update_workorder(
            first.public_id,
            title="Should not stick",
            blocked_by=[second.public_id],
        )

    assert workorders.get_workorder(first.public_id).title == "First"
    assert workorders.get_workorder(first.public_id).links.blocked_by == ()
    assert [
        link.workorder_id for link in workorders.get_workorder(second.public_id).links.blocked_by
    ] == [first.public_id]


def test_longer_blocking_cycle_is_rejected(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    first = workorders.create_workorder("Backend", "First", "Brief")
    second = workorders.create_workorder("Backend", "Second", "Brief")
    third = workorders.create_workorder("Backend", "Third", "Brief")
    workorders.update_workorder(second.public_id, blocked_by=[first.public_id])
    workorders.update_workorder(third.public_id, blocked_by=[second.public_id])

    with pytest.raises(ConflictError, match=r"A-1 -> A-2 -> A-3 -> A-1"):
        workorders.update_workorder(first.public_id, blocked_by=[third.public_id])


def test_shared_blockers_do_not_look_like_a_cycle(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    root = workorders.create_workorder("Backend", "Root", "Brief")
    left = workorders.create_workorder("Backend", "Left", "Brief", blocked_by=[root.public_id])
    right = workorders.create_workorder("Backend", "Right", "Brief", blocked_by=[root.public_id])

    leaf = workorders.create_workorder(
        "Backend",
        "Leaf",
        "Brief",
        blocked_by=[left.public_id, right.public_id],
    )

    assert [link.workorder_id for link in leaf.links.blocked_by] == [
        left.public_id,
        right.public_id,
    ]


def test_removing_a_blocker_allows_the_reverse_dependency(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    first = workorders.create_workorder("Backend", "First", "Brief")
    second = workorders.create_workorder(
        "Backend",
        "Second",
        "Brief",
        blocked_by=[first.public_id],
    )

    workorders.update_workorder(second.public_id, blocked_by=[])
    updated = workorders.update_workorder(first.public_id, blocked_by=[second.public_id])

    assert [link.workorder_id for link in updated.links.blocked_by] == [second.public_id]


def test_link_order_is_stable_across_multi_letter_shorthands(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    for number in range(27):
        groups.create_group(f"Group {number}", "Brief")
    z_group = groups.get_group("Group 25").shorthand
    aa_group = groups.get_group("Group 26").shorthand
    assert (z_group, aa_group) == ("Z", "AA")
    z = workorders.create_workorder("Group 25", "Z task", "Brief")
    aa = workorders.create_workorder("Group 26", "AA task", "Brief")
    target = workorders.create_workorder("Group 0", "Target", "Brief")

    updated = workorders.update_workorder(
        target.public_id,
        blocked_by=[z.public_id, aa.public_id],
    )
    assert [link.workorder_id for link in updated.links.blocked_by] == [
        z.public_id,
        aa.public_id,
    ]

    history_before = workorders.get_workorder_history(target.public_id).total
    workorders.update_workorder(
        target.public_id,
        blocked_by=[z.public_id, aa.public_id],
    )
    assert workorders.get_workorder_history(target.public_id).total == history_before


def test_workorder_cannot_link_to_itself(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    workorder = workorders.create_workorder("Backend", "Task", "Brief")

    with pytest.raises(ValidationError, match="cannot link to itself"):
        workorders.update_workorder(
            workorder.public_id,
            blocked_by=[workorder.public_id],
        )

    with pytest.raises(ValidationError, match="cannot link to itself"):
        workorders.update_workorder(
            workorder.public_id,
            relates_to=[workorder.public_id],
        )


def test_link_ids_are_normalized_and_deduplicated(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    blocker = workorders.create_workorder("Backend", "Blocker", "Brief")
    blocked = workorders.create_workorder(
        "Backend",
        "Blocked",
        "Brief",
        blocked_by=[blocker.public_id.lower(), blocker.public_id],
    )

    assert [link.workorder_id for link in blocked.links.blocked_by] == ["A-1"]


def test_complete_workorder_records_status_and_evidence(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    workorder = workorders.create_workorder("Backend", "Verify behavior", "Brief")

    completed = workorders.complete_workorder(
        workorder.public_id,
        observation="Verified against clang-format 23.1.5.",
    )

    assert completed.status is WorkorderStatus.DONE
    history = workorders.get_workorder_history(workorder.public_id)
    assert [entry.action for entry in history.items] == [
        "observation_added",
        "updated",
        "created",
    ]
    assert history.items[1].changes["status"] == {"from": "open", "to": "done"}
    assert history.items[1].changes["closed_at"]["to"] == completed.closed_at


def test_complete_workorder_without_observation(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    workorder = workorders.create_workorder("Backend", "Task", "Brief")

    completed = workorders.complete_workorder(workorder.public_id)

    assert completed.status is WorkorderStatus.DONE
    assert completed.observation_count == 0
    history = workorders.get_workorder_history(workorder.public_id)
    assert [entry.action for entry in history.items] == ["updated", "created"]


def test_complete_workorder_rolls_back_on_invalid_evidence(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    workorder = workorders.create_workorder("Backend", "Task", "Brief")

    with pytest.raises(ValidationError, match="own workorder"):
        workorders.complete_workorder(
            workorder.public_id,
            observation="Evidence",
            related_workorder_id=workorder.public_id,
        )

    assert workorders.get_workorder(workorder.public_id).status is WorkorderStatus.OPEN
    assert workorders.get_workorder(workorder.public_id).observation_count == 0


def test_complete_workorder_rejects_done_and_cancelled(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    done = workorders.create_workorder("Backend", "Done", "Brief", status="done")
    cancelled = workorders.create_workorder("Backend", "Cancelled", "Brief", status="cancelled")

    with pytest.raises(ConflictError, match="already done"):
        workorders.complete_workorder(done.public_id)
    with pytest.raises(ConflictError, match="cancelled"):
        workorders.complete_workorder(cancelled.public_id)


def test_complete_unknown_workorder_raises(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    _, workorders, _ = repositories

    with pytest.raises(NotFoundError, match="A-1"):
        workorders.complete_workorder("A-1")


def test_tags_are_normalized_and_returned(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    workorder = workorders.create_workorder(
        "Backend",
        "Task",
        "Brief",
        tags=["Docs", " hook ", "docs"],
    )

    assert workorder.tags == ("docs", "hook")
    assert workorders.get_workorder(workorder.public_id).tags == ("docs", "hook")
    assert workorders.list_workorders().items[0].tags == ("docs", "hook")


def test_tags_can_be_replaced_and_cleared(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    workorder = workorders.create_workorder(
        "Backend",
        "Task",
        "Brief",
        tags=["docs"],
    )

    replaced = workorders.update_workorder(workorder.public_id, tags=["hook", "ctest"])
    cleared = workorders.update_workorder(workorder.public_id, tags=[])

    assert replaced.tags == ("ctest", "hook")
    assert cleared.tags == ()
    history = workorders.get_workorder_history(workorder.public_id)
    assert history.items[0].changes == {"tags": {"from": ["ctest", "hook"], "to": []}}
    assert history.items[1].changes == {"tags": {"from": ["docs"], "to": ["ctest", "hook"]}}


def test_list_workorders_filters_by_all_requested_tags(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    groups.create_group("Frontend", "Frontend work")
    docs_hook = workorders.create_workorder(
        "Backend",
        "Docs hook",
        "Brief",
        tags=["docs", "hook"],
    )
    workorders.create_workorder("Backend", "Docs only", "Brief", tags=["docs"])
    workorders.create_workorder("Frontend", "Hook only", "Brief", tags=["hook"])

    assert [item.public_id for item in workorders.list_workorders(tags=["docs", "hook"]).items] == [
        docs_hook.public_id
    ]
    assert {item.public_id for item in workorders.list_workorders(tags=["docs"]).items} == {
        "A-1",
        "A-2",
    }
    assert workorders.list_workorders(tags=["missing"]).total == 0


@pytest.mark.parametrize("tags", [[""], ["x" * 51], [1], ["line\nbreak"], ["tab\there"]])
def test_invalid_tags_are_rejected(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
    tags: list[object],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")

    with pytest.raises(ValidationError, match="tags"):
        workorders.create_workorder("Backend", "Task", "Brief", tags=tags)


def test_archived_workorders_are_excluded_but_retrievable(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    workorder = workorders.create_workorder("Backend", "Task", "Brief")

    archived = workorders.set_workorder_archived(workorder.public_id, True)

    assert archived.archived_at is not None
    assert archived.archived_by is ArchiveSource.WORKORDER
    assert archived.group_archived_at is None
    assert workorders.list_workorders().total == 0
    assert workorders.list_workorders(include_archived=True).total == 1
    assert workorders.get_workorder(workorder.public_id).archived_at is not None

    restored = workorders.set_workorder_archived(workorder.public_id, False)
    assert restored.archived_at is None
    assert workorders.list_workorders().total == 1


def test_writes_to_archived_groups_are_rejected(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    workorder = workorders.create_workorder("Backend", "Task", "Brief")
    groups.set_group_archived("Backend", True)

    with pytest.raises(ConflictError, match="Group 'Backend' is archived"):
        workorders.create_workorder("Backend", "New task", "Brief")
    with pytest.raises(ConflictError, match="Group 'Backend' is archived"):
        workorders.create_workorders(
            "Backend",
            [WorkorderDraft(title="Batch task", brief="Brief")],
        )
    with pytest.raises(ConflictError, match="Group 'Backend' is archived"):
        workorders.update_workorder(workorder.public_id, title="Changed")
    with pytest.raises(ConflictError, match="Group 'Backend' is archived"):
        workorders.complete_workorder(workorder.public_id)
    with pytest.raises(ConflictError, match="Group 'Backend' is archived"):
        workorders.set_workorder_archived(workorder.public_id, False)

    groups.set_group_archived("Backend", False)
    assert workorders.update_workorder(workorder.public_id, title="Changed").title == ("Changed")
    assert workorders.create_workorder("Backend", "New task", "Brief").public_id == "A-2"


def test_writes_to_archived_workorders_are_rejected(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    workorder = workorders.create_workorder("Backend", "Task", "Brief")
    workorders.set_workorder_archived(workorder.public_id, True)

    with pytest.raises(ConflictError, match="Workorder 'A-1' is archived"):
        workorders.update_workorder(workorder.public_id, status="in_progress")
    with pytest.raises(ConflictError, match="Workorder 'A-1' is archived"):
        workorders.complete_workorder(workorder.public_id)

    restored = workorders.set_workorder_archived(workorder.public_id, False)
    assert restored.archived_at is None
    assert workorders.update_workorder(workorder.public_id, status="in_progress").status is (
        WorkorderStatus.IN_PROGRESS
    )


def test_archived_group_hides_its_workorders(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    workorder = workorders.create_workorder("Backend", "Task", "Brief")

    group = groups.set_group_archived("Backend", True)

    assert workorders.list_workorders().total == 0
    assert workorders.list_workorders(include_archived=True).total == 1
    fetched = workorders.get_workorder(workorder.public_id)
    assert fetched.archived_at == group.archived_at
    assert fetched.archived_by is ArchiveSource.GROUP
    assert fetched.group_archived_at == group.archived_at
    assert fetched.title == "Task"

    # Every hidden row carries an effective archive timestamp and a source.
    all_rows = workorders.list_workorders(include_archived=True).items
    visible_ids = {item.public_id for item in workorders.list_workorders().items}
    for row in all_rows:
        assert (row.public_id in visible_ids) == (row.archived_at is None)
        assert (row.archived_at is None) == (row.archived_by is None)

    groups.set_group_archived("Backend", False)
    assert workorders.list_workorders().total == 1


def test_workorder_archive_takes_precedence_over_group_archive(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    workorder = workorders.create_workorder("Backend", "Task", "Brief")
    own = workorders.set_workorder_archived(workorder.public_id, True)
    group = groups.set_group_archived("Backend", True)

    fetched = workorders.get_workorder(workorder.public_id)

    assert fetched.archived_at == own.archived_at
    assert fetched.archived_by is ArchiveSource.WORKORDER
    assert fetched.group_archived_at == group.archived_at

    groups.set_group_archived("Backend", False)
    still_archived = workorders.get_workorder(workorder.public_id)
    assert still_archived.archived_by is ArchiveSource.WORKORDER
    assert still_archived.group_archived_at is None


def test_archived_workorder_archive_is_idempotent(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    workorder = workorders.create_workorder("Backend", "Task", "Brief")

    first = workorders.set_workorder_archived(workorder.public_id, True)
    second = workorders.set_workorder_archived(workorder.public_id, True)

    assert first.archived_at == second.archived_at


def test_blocked_status_cannot_be_completed(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    workorder = workorders.create_workorder(
        "Backend",
        "Blocked",
        "Brief",
        status="blocked",
    )
    assert workorder.links.is_blocked is True

    with pytest.raises(ConflictError, match="has status 'blocked'"):
        workorders.complete_workorder(workorder.public_id)
    with pytest.raises(ConflictError, match="has status 'blocked'"):
        workorders.update_workorder(workorder.public_id, status="done")

    assert workorders.get_workorder(workorder.public_id).status is WorkorderStatus.BLOCKED
    workorders.update_workorder(workorder.public_id, status="in_progress")
    assert workorders.complete_workorder(workorder.public_id).status is WorkorderStatus.DONE


def test_complete_rejects_an_open_blocker(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    blocker = workorders.create_workorder("Backend", "Blocker", "Brief")
    blocked = workorders.create_workorder(
        "Backend",
        "Blocked",
        "Brief",
        blocked_by=[blocker.public_id],
    )

    with pytest.raises(ConflictError, match="blocked by A-1"):
        workorders.complete_workorder(
            blocked.public_id,
            observation="Should not be recorded",
        )

    unchanged = workorders.get_workorder(blocked.public_id)
    assert unchanged.status is WorkorderStatus.OPEN
    assert unchanged.closed_at is None
    assert unchanged.observation_count == 0

    workorders.complete_workorder(blocker.public_id)
    assert workorders.complete_workorder(blocked.public_id).status is WorkorderStatus.DONE


def test_update_done_rejects_an_open_blocker_and_rolls_back(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    blocker = workorders.create_workorder("Backend", "Blocker", "Brief")
    blocked = workorders.create_workorder(
        "Backend",
        "Blocked",
        "Brief",
        blocked_by=[blocker.public_id],
    )

    with pytest.raises(ConflictError, match="blocked by A-1"):
        workorders.update_workorder(
            blocked.public_id,
            title="Should not stick",
            status="done",
        )

    unchanged = workorders.get_workorder(blocked.public_id)
    assert unchanged.status is WorkorderStatus.OPEN
    assert unchanged.title == "Blocked"

    # Removing the blocker and completing in one update is allowed.
    completed = workorders.update_workorder(
        blocked.public_id,
        status="done",
        blocked_by=[],
    )
    assert completed.status is WorkorderStatus.DONE
    assert completed.links.blocked_by == ()


def test_adding_an_open_blocker_to_a_done_workorder_is_rejected(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    blocker = workorders.create_workorder("Backend", "Blocker", "Brief")
    done = workorders.create_workorder("Backend", "Done", "Brief", status="done")

    with pytest.raises(ConflictError, match="blocked by A-1"):
        workorders.update_workorder(
            done.public_id,
            blocked_by=[blocker.public_id],
        )

    assert workorders.get_workorder(done.public_id).links.blocked_by == ()


def test_create_done_with_an_open_blocker_is_rejected(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    blocker = workorders.create_workorder("Backend", "Blocker", "Brief")

    with pytest.raises(ConflictError, match="blocked by A-1"):
        workorders.create_workorder(
            "Backend",
            "Done but blocked",
            "Brief",
            status="done",
            blocked_by=[blocker.public_id],
        )

    assert workorders.list_workorders().total == 1
    assert workorders.create_workorder("Backend", "Next", "Brief").public_id == "A-2"


def test_is_blocked_reflects_status_and_open_blockers() -> None:
    open_blocker = WorkorderLink("A-1", WorkorderStatus.OPEN)
    for status in (WorkorderStatus.DONE, WorkorderStatus.CANCELLED):
        links = WorkorderLinks(
            source_status=status,
            blocks=(),
            blocked_by=(open_blocker,),
            relates=(),
        )
        assert links.is_blocked is False

    blocked_without_links = WorkorderLinks(
        source_status=WorkorderStatus.BLOCKED,
        blocks=(),
        blocked_by=(),
        relates=(),
    )
    assert blocked_without_links.is_blocked is True

    open_without_links = WorkorderLinks(
        source_status=WorkorderStatus.OPEN,
        blocks=(),
        blocked_by=(),
        relates=(),
    )
    assert open_without_links.is_blocked is False


def test_get_workorder_reports_legacy_done_workorder_as_not_blocked(
    tmp_path: Path,
) -> None:
    database = Database(tmp_path / "legacy.sqlite")
    database.initialize()
    groups = GroupRepository(database)
    workorders = WorkorderRepository(database)
    groups.create_group("Backend", "Backend work")
    blocker = workorders.create_workorder("Backend", "Blocker", "Brief")
    target = workorders.create_workorder(
        "Backend",
        "Legacy done",
        "Brief",
        blocked_by=[blocker.public_id],
    )
    connection = database.connect()
    try:
        connection.execute(
            "UPDATE workorders SET status = 'done', closed_at = updated_at WHERE public_id = ?",
            (target.public_id,),
        )
    finally:
        connection.close()

    fetched = workorders.get_workorder(target.public_id)

    assert fetched.status is WorkorderStatus.DONE
    assert fetched.links.blocked_by[0].workorder_id == blocker.public_id
    assert fetched.links.is_blocked is False

    # Unrelated edits are still possible, and the stale blocker can be removed.
    renamed = workorders.update_workorder(target.public_id, title="Legacy renamed")
    assert renamed.title == "Legacy renamed"
    cleared = workorders.update_workorder(target.public_id, blocked_by=[])
    assert cleared.links.blocked_by == ()


def test_closed_at_tracks_lifecycle(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    open_workorder = workorders.create_workorder("Backend", "Open", "Brief")
    done_workorder = workorders.create_workorder("Backend", "Done", "Brief", status="done")
    cancelled_workorder = workorders.create_workorder(
        "Backend",
        "Cancelled",
        "Brief",
        status="cancelled",
    )

    assert open_workorder.closed_at is None
    assert done_workorder.closed_at == done_workorder.created_at
    assert cancelled_workorder.closed_at == cancelled_workorder.created_at

    completed = workorders.complete_workorder(open_workorder.public_id)
    assert completed.closed_at == completed.updated_at

    reopened = workorders.update_workorder(completed.public_id, status="in_progress")
    assert reopened.closed_at is None
    assert workorders.get_workorder_history(completed.public_id).items[0].changes["closed_at"] == {
        "from": completed.closed_at,
        "to": None,
    }


def test_list_workorders_filters_by_closed_date(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    first = workorders.create_workorder("Backend", "First", "Brief", status="done")
    workorders.create_workorder("Backend", "Second", "Brief", status="done")
    workorders.create_workorder("Backend", "Still open", "Brief")

    after_first = workorders.list_workorders(
        status="done",
        closed_after=first.closed_at,
    )
    before_second = workorders.list_workorders(
        status="done",
        closed_before=first.closed_at,
    )

    assert [item.public_id for item in after_first.items] == ["A-2", "A-1"]
    assert [item.public_id for item in before_second.items] == ["A-1"]


def test_closed_date_filters_require_iso_timestamps(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    _, workorders, _ = repositories

    with pytest.raises(ValidationError, match="closed_after"):
        workorders.list_workorders(closed_after="last tuesday")


def test_history_paginates_newest_first(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    workorder = workorders.create_workorder("Backend", "Title", "Brief")
    for status in ("in_progress", "blocked", "in_progress"):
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


def test_history_bounds_long_values_with_a_fingerprint(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    description = "x" * 100_000
    workorder = workorders.create_workorder(
        "Backend",
        "Large",
        "Brief",
        description=description,
    )

    created = workorders.get_workorder_history(workorder.public_id).items[0]
    marker = created.changes["description"]["to"]

    assert marker["truncated"] is True
    assert marker["length"] == 100_000
    assert len(marker["sha256"]) == 64
    assert "x" * 300 not in json.dumps(created.changes)
    assert len(json.dumps(created.changes)) < 1_000


def test_history_truncates_only_values_over_the_limit(
    repositories: tuple[GroupRepository, WorkorderRepository, CounterClock],
) -> None:
    groups, workorders, _ = repositories
    groups.create_group("Backend", "Backend work")
    workorder = workorders.create_workorder("Backend", "Small", "Brief", description="short")

    created = workorders.get_workorder_history(workorder.public_id).items[0]

    assert created.changes["description"]["to"] == "short"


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
