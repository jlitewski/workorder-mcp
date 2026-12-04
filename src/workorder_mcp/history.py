"""Append-only workorder history helpers."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any

# Long values are replaced by a fingerprint so history stays bounded while
# still proving that a field changed.
MAX_HISTORY_VALUE_LENGTH = 200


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
    bounded_changes = {
        field: _bound_change(change) for field, change in changes.items()
    }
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
            json.dumps(bounded_changes, sort_keys=True, separators=(",", ":")),
            created_at,
        ),
    )


def _bound_change(change: Any) -> Any:
    if isinstance(change, dict) and ("from" in change or "to" in change):
        return {
            key: _bound_value(value) if key in {"from", "to"} else value
            for key, value in change.items()
        }
    return change


def _bound_value(value: Any) -> Any:
    if isinstance(value, str) and len(value) > MAX_HISTORY_VALUE_LENGTH:
        return {
            "truncated": True,
            "length": len(value),
            "sha256": hashlib.sha256(value.encode("utf-8")).hexdigest(),
        }
    return value
