from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

from workorder_mcp.db import Database
from workorder_mcp.groups import GroupRepository
from workorder_mcp.shorthand import index_to_shorthand
from workorder_mcp.workorders import WorkorderRepository


def make_repositories(
    tmp_path: Path,
) -> tuple[Database, GroupRepository, WorkorderRepository]:
    database = Database(tmp_path / "project" / ".agents" / "workorders.sqlite")
    database.initialize()
    return (
        database,
        GroupRepository(database),
        WorkorderRepository(database),
    )


def test_concurrent_group_creation_allocates_unique_shorthands(tmp_path: Path) -> None:
    _, groups, _ = make_repositories(tmp_path)
    worker_count = 12
    barrier = Barrier(worker_count)

    def create_group(index: int) -> str:
        barrier.wait()
        return groups.create_group(f"Group {index}", "Brief").shorthand

    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        shorthands = list(executor.map(create_group, range(worker_count)))

    assert set(shorthands) == {index_to_shorthand(index) for index in range(1, worker_count + 1)}
    assert groups.list_groups().total == worker_count


def test_concurrent_workorder_creation_allocates_unique_ids(tmp_path: Path) -> None:
    _, groups, workorders = make_repositories(tmp_path)
    groups.create_group("Backend", "Brief")
    worker_count = 16
    barrier = Barrier(worker_count)

    def create_workorder(index: int) -> str:
        barrier.wait()
        return workorders.create_workorder(
            "Backend",
            f"Task {index}",
            "Brief",
        ).public_id

    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        workorder_ids = list(executor.map(create_workorder, range(worker_count)))

    assert set(workorder_ids) == {f"A-{index}" for index in range(1, worker_count + 1)}
    assert workorders.list_workorders(group="Backend").total == worker_count
