"""Append-only workorder history helpers."""

from __future__ import annotations

import json
import sqlite3
from typing import Any


def append_history(
    connection: sqlite3.Connection,
    workorder_id: int,
    *,
    action: str,
    changes: dict[str, Any],
    created_at: str,
) -> None:
    """Append an immutable history event for a workorder."""

    sequence = int(
        connection.execute(
            """
            SELECT COALESCE(MAX(sequence), 0) + 1
            FROM workorder_history
            WHERE workorder_id = ?
            """,
            (workorder_id,),
        ).fetchone()[0]
    )
    connection.execute(
        """
        INSERT INTO workorder_history (
            workorder_id, sequence, action, changes_json, created_at
        ) VALUES (?, ?, ?, ?, ?)
        """,
        (
            workorder_id,
            sequence,
            action,
            json.dumps(changes, sort_keys=True, separators=(",", ":")),
            created_at,
        ),
    )
