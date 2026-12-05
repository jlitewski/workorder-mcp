from __future__ import annotations

from pathlib import Path

import pytest

from workorder_mcp.db import Database
from workorder_mcp.errors import ConflictError, NotFoundError, ValidationError
from workorder_mcp.groups import GroupRepository

FIXED_TIME = "2026-12-02T12:00:00.000Z"


@pytest.fixture
def repository(tmp_path: Path) -> GroupRepository:
    database = Database(tmp_path / "project" / ".agents" / "workorders.sqlite")
    database.initialize()
    return GroupRepository(database, clock=lambda: FIXED_TIME)


def test_create_group_allocates_first_shorthand(repository: GroupRepository) -> None:
    group = repository.create_group("Backend", "Backend API work")

    assert group.name == "Backend"
    assert group.shorthand == "A"
    assert group.brief == "Backend API work"
    assert group.description == ""
    assert group.created_at == FIXED_TIME


def test_create_group_trims_text(repository: GroupRepository) -> None:
    group = repository.create_group(
        "  Backend  ",
        "  Backend API work  ",
        "  Longer description  ",
    )

    assert group.name == "Backend"
    assert group.brief == "Backend API work"
    assert group.description == "Longer description"


def test_duplicate_group_name_is_case_insensitive(repository: GroupRepository) -> None:
    repository.create_group("Backend", "Backend API work")

    with pytest.raises(ConflictError, match="already exists"):
        repository.create_group("backend", "Other work")


def test_group_name_reserved_by_existing_shorthand(
    repository: GroupRepository,
) -> None:
    repository.create_group("Backend", "Backend API work")

    with pytest.raises(ConflictError, match="reserved by an existing shorthand"):
        repository.create_group("A", "Conflicting name")


def test_group_can_share_its_own_generated_shorthand(
    repository: GroupRepository,
) -> None:
    group = repository.create_group("A", "Named like the first shorthand")

    assert group.shorthand == "A"
    assert repository.get_group("A").id == group.id


def test_allocated_shorthand_skips_existing_group_name(
    repository: GroupRepository,
) -> None:
    first = repository.create_group("B", "This name blocks shorthand B")
    second = repository.create_group("Backend", "This should skip B")

    assert first.shorthand == "A"
    assert second.shorthand == "C"


def test_sequence_wraps_from_z_to_aa(repository: GroupRepository) -> None:
    shorthands = [
        repository.create_group(f"Group {number}", "Brief").shorthand for number in range(1, 28)
    ]

    assert shorthands[0] == "A"
    assert shorthands[25] == "Z"
    assert shorthands[26] == "AA"


def test_allocated_shorthand_skips_existing_long_name(
    repository: GroupRepository,
) -> None:
    repository.create_group("AA", "Blocks the future AA shorthand")
    for number in range(1, 26):
        repository.create_group(f"Group {number}", "Brief")

    next_group = repository.create_group("Next group", "Should skip AA")

    assert next_group.shorthand == "AB"


def test_get_group_by_name_is_case_insensitive(repository: GroupRepository) -> None:
    group = repository.create_group("Backend", "Backend API work")

    assert repository.get_group("backend").id == group.id


def test_get_group_by_shorthand_is_case_insensitive(
    repository: GroupRepository,
) -> None:
    group = repository.create_group("Backend", "Backend API work")

    assert repository.get_group("a").id == group.id


def test_get_group_brief_and_description(repository: GroupRepository) -> None:
    repository.create_group("Backend", "Backend API work", "Longer context")

    assert repository.get_group_brief("a") == "Backend API work"
    assert repository.get_group_description("A") == "Longer context"


def test_get_group_description_returns_empty_string_when_absent(
    repository: GroupRepository,
) -> None:
    repository.create_group("Backend", "Backend API work")

    assert repository.get_group_description("A") == ""


def test_get_unknown_group_raises_not_found(repository: GroupRepository) -> None:
    with pytest.raises(NotFoundError, match="was not found"):
        repository.get_group("missing")


def test_list_groups_orders_by_shorthand(repository: GroupRepository) -> None:
    repository.create_group("First", "Brief")
    repository.create_group("Second", "Brief")
    repository.create_group("Third", "Brief")

    page = repository.list_groups()

    assert [group.shorthand for group in page.items] == ["A", "B", "C"]
    assert page.total == 3
    assert page.count == 3
    assert page.has_more is False
    assert page.next_offset is None


def test_list_groups_searches_name_brief_and_description(
    repository: GroupRepository,
) -> None:
    repository.create_group("Backend", "API work")
    repository.create_group("Docs", "Writing", "CTest hook documentation")
    repository.create_group("Release", "Tagging")

    assert [group.name for group in repository.list_groups(query="docs").items] == ["Docs"]
    assert [group.name for group in repository.list_groups(query="API").items] == ["Backend"]
    assert [group.name for group in repository.list_groups(query="ctest hook").items] == [
        "Docs"
    ]
    assert repository.list_groups(query="   ").total == 3
    assert repository.list_groups(query="missing").total == 0


def test_update_group_changes_fields_and_keeps_shorthand(
    repository: GroupRepository,
) -> None:
    repository.create_group("Backend", "Old brief", "Old description")

    updated = repository.update_group(
        "A",
        name="Service",
        brief="New brief",
        description="New description",
    )

    assert updated.name == "Service"
    assert updated.shorthand == "A"
    assert updated.brief == "New brief"
    assert updated.description == "New description"
    assert repository.get_group("service").name == "Service"


def test_update_group_can_clear_description(repository: GroupRepository) -> None:
    repository.create_group("Backend", "Brief", "Longer context")

    updated = repository.update_group("Backend", description="")

    assert updated.description == ""


def test_update_group_rejects_name_conflicts(repository: GroupRepository) -> None:
    repository.create_group("Backend", "Brief")
    repository.create_group("Frontend", "Brief")

    with pytest.raises(ConflictError, match="already exists"):
        repository.update_group("Frontend", name="backend")
    with pytest.raises(ConflictError, match="reserved"):
        repository.update_group("Frontend", name="A")


def test_update_group_allows_its_own_name_and_shorthand(
    repository: GroupRepository,
) -> None:
    repository.create_group("Backend", "Brief")

    renamed = repository.update_group("Backend", name="Backend")
    shorthand_named = repository.update_group("Backend", name="A")

    assert renamed.name == "Backend"
    assert shorthand_named.name == "A"
    assert shorthand_named.shorthand == "A"


def test_update_group_rejects_archived_group(repository: GroupRepository) -> None:
    repository.create_group("Backend", "Old brief")
    repository.set_group_archived("Backend", True)

    with pytest.raises(ConflictError, match="Group 'Backend' is archived"):
        repository.update_group("Backend", brief="New brief")

    repository.set_group_archived("Backend", False)
    assert repository.update_group("Backend", brief="New brief").brief == "New brief"


def test_archived_groups_are_excluded_from_lists_but_retrievable(
    repository: GroupRepository,
) -> None:
    repository.create_group("Backend", "Brief")
    repository.create_group("Frontend", "Brief")

    archived = repository.set_group_archived("Backend", True)
    assert archived.archived_at is not None
    assert [group.name for group in repository.list_groups().items] == ["Frontend"]
    assert repository.get_group("Backend").name == "Backend"
    assert [
        group.name
        for group in repository.list_groups(include_archived=True).items
    ] == ["Backend", "Frontend"]

    restored = repository.set_group_archived("Backend", False)
    assert restored.archived_at is None
    assert repository.list_groups().total == 2


def test_archiving_is_idempotent(repository: GroupRepository) -> None:
    repository.create_group("Backend", "Brief")

    first = repository.set_group_archived("Backend", True)
    second = repository.set_group_archived("Backend", True)

    assert first.archived_at == second.archived_at


def test_list_groups_search_treats_wildcards_literally(
    repository: GroupRepository,
) -> None:
    repository.create_group("Percent", "100% coverage")

    assert repository.list_groups(query="%").total == 1
    assert repository.list_groups(query="_").total == 0


def test_list_groups_paginates(repository: GroupRepository) -> None:
    for number in range(1, 4):
        repository.create_group(f"Group {number}", "Brief")

    first_page = repository.list_groups(limit=2)
    second_page = repository.list_groups(limit=2, offset=2)

    assert [group.shorthand for group in first_page.items] == ["A", "B"]
    assert first_page.has_more is True
    assert first_page.next_offset == 2
    assert [group.shorthand for group in second_page.items] == ["C"]
    assert second_page.has_more is False
    assert second_page.next_offset is None


@pytest.mark.parametrize("limit", [0, 101])
def test_list_groups_rejects_invalid_limit(
    repository: GroupRepository,
    limit: int,
) -> None:
    with pytest.raises(ValidationError, match="limit"):
        repository.list_groups(limit=limit)


def test_list_groups_rejects_negative_offset(repository: GroupRepository) -> None:
    with pytest.raises(ValidationError, match="offset"):
        repository.list_groups(offset=-1)


@pytest.mark.parametrize(
    ("name", "brief"),
    [
        ("", "Brief"),
        ("   ", "Brief"),
        ("Name", ""),
        ("Name", "   "),
    ],
)
def test_create_group_rejects_empty_required_text(
    repository: GroupRepository,
    name: str,
    brief: str,
) -> None:
    with pytest.raises(ValidationError):
        repository.create_group(name, brief)


def test_create_group_rejects_overlong_name(repository: GroupRepository) -> None:
    with pytest.raises(ValidationError, match="at most"):
        repository.create_group("x" * 101, "Brief")


def test_get_group_rejects_empty_identifier(repository: GroupRepository) -> None:
    with pytest.raises(ValidationError, match="must not be empty"):
        repository.get_group("   ")
