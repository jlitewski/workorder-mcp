"""Archive-state guards for content mutations."""

from __future__ import annotations

import sqlite3

from workorder_mcp.errors import ConflictError


def require_group_active(row: sqlite3.Row, *, action: str) -> None:
    """Reject content writes to an archived group."""

    if row["archived_at"] is None:
        return
    name = str(row["name"])
    raise ConflictError(
        f"Group '{name}' is archived; restore it with "
        f"archiveGroup(name_or_shorthand='{name}', archived=False) before {action}."
    )


def require_workorder_active(
    connection: sqlite3.Connection,
    public_id: str,
) -> None:
    """Reject content writes to an archived workorder or its archived group."""

    row = connection.execute(
        """
        SELECT
            g.name AS group_name,
            g.archived_at AS group_archived_at,
            w.archived_at AS workorder_archived_at
        FROM workorders w
        JOIN groups g ON g.id = w.group_id
        WHERE w.public_id = ?
        """,
        (public_id,),
    ).fetchone()
    if row is None:
        # The caller owns the not-found error and message.
        return

    if row["workorder_archived_at"] is not None:
        raise ConflictError(
            f"Workorder '{public_id}' is archived; restore it with "
            f"archiveWorkorder(workorder_id='{public_id}', archived=False) "
            f"before modifying it."
        )
    if row["group_archived_at"] is not None:
        group_name = str(row["group_name"])
        raise ConflictError(
            f"Group '{group_name}' is archived; restore it with "
            f"archiveGroup(name_or_shorthand='{group_name}', archived=False) "
            f"before modifying its workorders."
        )
