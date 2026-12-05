"""Workorder dependency-link, cycle, and completion guards."""

from __future__ import annotations

import sqlite3
from collections import deque
from collections.abc import Sequence

from workorder_mcp.errors import ConflictError, NotFoundError, ValidationError
from workorder_mcp.identifiers import normalize_workorder_id
from workorder_mcp.models import (
    WorkorderLink,
    WorkorderLinks,
    WorkorderStatus,
)
from workorder_mcp.shorthand import shorthand_to_index

MAX_LINKS_PER_WORKORDER = 100


def normalize_link_ids(
    value: Sequence[str] | None,
    *,
    field: str,
) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise ValidationError(f"{field} must be a list of workorder IDs.")
    if len(value) > MAX_LINKS_PER_WORKORDER:
        raise ValidationError(
            f"{field} must contain at most {MAX_LINKS_PER_WORKORDER} workorder IDs."
        )
    normalized: list[str] = []
    seen: set[str] = set()
    for item in value:
        public_id = normalize_workorder_id(item)
        if public_id not in seen:
            seen.add(public_id)
            normalized.append(public_id)
    normalized.sort(key=link_sort_key)
    return tuple(normalized)


def link_sort_key(public_id: str) -> tuple[int, int]:
    shorthand, _, number = public_id.rpartition("-")
    return shorthand_to_index(shorthand), int(number)


def resolve_link_targets(
    connection: sqlite3.Connection,
    public_ids: Sequence[str],
    *,
    source_public_id: str,
) -> dict[str, int]:
    if not public_ids:
        return {}
    placeholders = ", ".join("?" for _ in public_ids)
    rows = connection.execute(
        f"SELECT id, public_id FROM workorders WHERE public_id IN ({placeholders})",
        public_ids,
    ).fetchall()
    found = {str(row["public_id"]): int(row["id"]) for row in rows}
    missing = [public_id for public_id in public_ids if public_id not in found]
    if missing:
        raise NotFoundError("Linked workorder(s) not found: " + ", ".join(missing) + ".")
    if source_public_id in found:
        raise ValidationError("A workorder cannot link to itself.")
    return found


def assert_no_block_cycle(
    connection: sqlite3.Connection,
    *,
    workorder_id: int,
    source_public_id: str,
    blocker_public_ids: Sequence[str],
    replacing_inbound: bool,
) -> None:
    """Reject blockers that would close a cycle in the blocks graph.

    Edges are stored blocker -> blocked. When *replacing_inbound* is true, the
    source workorder's current inbound block edges are about to be deleted, so
    they are excluded from the walk.
    """

    targets = set(blocker_public_ids)
    if not targets:
        return

    inbound_filter = "AND l.to_workorder_id <> ?" if replacing_inbound else ""
    parameters: tuple[object, ...] = (workorder_id,) if replacing_inbound else ()
    rows = connection.execute(
        f"""
        SELECT blocker.public_id AS blocker_id, blocked.public_id AS blocked_id
        FROM workorder_links l
        JOIN workorders blocker ON blocker.id = l.from_workorder_id
        JOIN workorders blocked ON blocked.id = l.to_workorder_id
        WHERE l.link_type = 'blocks'
          {inbound_filter}
        """,
        parameters,
    ).fetchall()

    adjacency: dict[str, list[str]] = {}
    for row in rows:
        adjacency.setdefault(str(row["blocker_id"]), []).append(str(row["blocked_id"]))

    parents: dict[str, str | None] = {source_public_id: None}
    queue: deque[str] = deque([source_public_id])
    closed_target: str | None = None
    while queue:
        current = queue.popleft()
        if current in targets:
            closed_target = current
            break
        for neighbour in adjacency.get(current, ()):
            if neighbour not in parents:
                parents[neighbour] = current
                queue.append(neighbour)

    if closed_target is None:
        return

    path: list[str] = []
    node: str | None = closed_target
    while node is not None:
        path.append(node)
        node = parents[node]
    path.reverse()
    cycle = " -> ".join([*path, source_public_id])
    raise ConflictError(
        f"Workorder '{source_public_id}' cannot be blocked by "
        f"'{closed_target}': that creates a dependency cycle ({cycle})."
    )


def _insert_link(
    connection: sqlite3.Connection,
    *,
    from_workorder_id: int,
    to_workorder_id: int,
    link_type: str,
    created_at: str,
) -> None:
    connection.execute(
        """
        INSERT INTO workorder_links (
            from_workorder_id, to_workorder_id, link_type, created_at
        ) VALUES (?, ?, ?, ?)
        """,
        (from_workorder_id, to_workorder_id, link_type, created_at),
    )


def insert_links(
    connection: sqlite3.Connection,
    *,
    workorder_id: int,
    source_public_id: str,
    blocked_by: Sequence[str],
    relates_to: Sequence[str],
    created_at: str,
) -> None:
    targets = resolve_link_targets(
        connection,
        tuple(dict.fromkeys((*blocked_by, *relates_to))),
        source_public_id=source_public_id,
    )
    assert_no_block_cycle(
        connection,
        workorder_id=workorder_id,
        source_public_id=source_public_id,
        blocker_public_ids=blocked_by,
        replacing_inbound=False,
    )
    for public_id in blocked_by:
        _insert_link(
            connection,
            from_workorder_id=targets[public_id],
            to_workorder_id=workorder_id,
            link_type="blocks",
            created_at=created_at,
        )
    for public_id in relates_to:
        _insert_link(
            connection,
            from_workorder_id=workorder_id,
            to_workorder_id=targets[public_id],
            link_type="relates",
            created_at=created_at,
        )


def replace_blocked_by(
    connection: sqlite3.Connection,
    *,
    workorder_id: int,
    source_public_id: str,
    blocked_by: Sequence[str],
    created_at: str,
) -> None:
    targets = resolve_link_targets(
        connection,
        tuple(blocked_by),
        source_public_id=source_public_id,
    )
    assert_no_block_cycle(
        connection,
        workorder_id=workorder_id,
        source_public_id=source_public_id,
        blocker_public_ids=blocked_by,
        replacing_inbound=True,
    )
    connection.execute(
        "DELETE FROM workorder_links WHERE to_workorder_id = ? AND link_type = 'blocks'",
        (workorder_id,),
    )
    for public_id in blocked_by:
        _insert_link(
            connection,
            from_workorder_id=targets[public_id],
            to_workorder_id=workorder_id,
            link_type="blocks",
            created_at=created_at,
        )


def replace_relates(
    connection: sqlite3.Connection,
    *,
    workorder_id: int,
    source_public_id: str,
    relates_to: Sequence[str],
    created_at: str,
) -> None:
    targets = resolve_link_targets(
        connection,
        tuple(relates_to),
        source_public_id=source_public_id,
    )
    connection.execute(
        """
        DELETE FROM workorder_links
        WHERE link_type = 'relates'
          AND (from_workorder_id = ? OR to_workorder_id = ?)
        """,
        (workorder_id, workorder_id),
    )
    for public_id in relates_to:
        _insert_link(
            connection,
            from_workorder_id=workorder_id,
            to_workorder_id=targets[public_id],
            link_type="relates",
            created_at=created_at,
        )


def current_blocked_by(connection: sqlite3.Connection, workorder_id: int) -> tuple[str, ...]:
    rows = connection.execute(
        """
        SELECT w.public_id
        FROM workorder_links l
        JOIN workorders w ON w.id = l.from_workorder_id
        WHERE l.to_workorder_id = ? AND l.link_type = 'blocks'
        ORDER BY w.group_id, w.number
        """,
        (workorder_id,),
    ).fetchall()
    return tuple(str(row["public_id"]) for row in rows)


def open_blocker_ids(connection: sqlite3.Connection, workorder_id: int) -> list[str]:
    rows = connection.execute(
        """
        SELECT blocker.public_id
        FROM workorder_links l
        JOIN workorders blocker ON blocker.id = l.from_workorder_id
        WHERE l.to_workorder_id = ?
          AND l.link_type = 'blocks'
          AND blocker.status NOT IN (?, ?)
        ORDER BY blocker.group_id, blocker.number
        """,
        (
            workorder_id,
            WorkorderStatus.DONE.value,
            WorkorderStatus.CANCELLED.value,
        ),
    ).fetchall()
    return [str(row["public_id"]) for row in rows]


def assert_not_blocked_for_completion(
    connection: sqlite3.Connection,
    *,
    workorder_id: int,
    public_id: str,
    current_status: WorkorderStatus,
) -> None:
    if current_status is WorkorderStatus.BLOCKED:
        raise ConflictError(
            f"Workorder '{public_id}' has status 'blocked'; move it to "
            "'open' or 'in_progress' before marking it done."
        )
    blockers = open_blocker_ids(connection, workorder_id)
    if blockers:
        raise ConflictError(
            f"Workorder '{public_id}' is blocked by {', '.join(blockers)}; "
            "complete or remove those blockers before marking it done."
        )


def current_relates(connection: sqlite3.Connection, workorder_id: int) -> tuple[str, ...]:
    rows = connection.execute(
        """
        SELECT w.public_id
        FROM workorder_links l
        JOIN workorders w ON w.id = CASE
            WHEN l.from_workorder_id = ? THEN l.to_workorder_id
            ELSE l.from_workorder_id
        END
        WHERE l.link_type = 'relates'
          AND (l.from_workorder_id = ? OR l.to_workorder_id = ?)
        ORDER BY w.group_id, w.number
        """,
        (workorder_id, workorder_id, workorder_id),
    ).fetchall()
    return tuple(str(row["public_id"]) for row in rows)


def load_links(
    connection: sqlite3.Connection,
    workorder_id: int,
    *,
    source_status: WorkorderStatus,
) -> WorkorderLinks:
    blocks = link_targets(
        connection,
        """
        SELECT w.public_id, w.status
        FROM workorder_links l
        JOIN workorders w ON w.id = l.to_workorder_id
        WHERE l.from_workorder_id = ? AND l.link_type = 'blocks'
        ORDER BY w.group_id, w.number
        """,
        (workorder_id,),
    )
    blocked_by = link_targets(
        connection,
        """
        SELECT w.public_id, w.status
        FROM workorder_links l
        JOIN workorders w ON w.id = l.from_workorder_id
        WHERE l.to_workorder_id = ? AND l.link_type = 'blocks'
        ORDER BY w.group_id, w.number
        """,
        (workorder_id,),
    )
    relates = link_targets(
        connection,
        """
        SELECT w.public_id, w.status
        FROM workorder_links l
        JOIN workorders w ON w.id = CASE
            WHEN l.from_workorder_id = ? THEN l.to_workorder_id
            ELSE l.from_workorder_id
        END
        WHERE l.link_type = 'relates'
          AND (l.from_workorder_id = ? OR l.to_workorder_id = ?)
        ORDER BY w.group_id, w.number
        """,
        (workorder_id, workorder_id, workorder_id),
    )
    return WorkorderLinks(
        source_status=source_status,
        blocks=blocks,
        blocked_by=blocked_by,
        relates=relates,
    )


def link_targets(
    connection: sqlite3.Connection,
    query: str,
    parameters: tuple[object, ...],
) -> tuple[WorkorderLink, ...]:
    rows = connection.execute(query, parameters).fetchall()
    return tuple(
        WorkorderLink(
            workorder_id=str(row["public_id"]),
            status=WorkorderStatus(row["status"]),
        )
        for row in rows
    )
