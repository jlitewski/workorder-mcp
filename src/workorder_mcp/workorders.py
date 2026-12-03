"""Workorder storage operations."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from typing import Any

from workorder_mcp.clock import utc_now
from workorder_mcp.db import Database
from workorder_mcp.errors import ConflictError, NotFoundError, ValidationError
from workorder_mcp.history import append_history
from workorder_mcp.identifiers import normalize_workorder_id
from workorder_mcp.models import (
    HistoryEntry,
    HistoryPage,
    Workorder,
    WorkorderKind,
    WorkorderPage,
    WorkorderStatus,
    WorkorderSummary,
)
from workorder_mcp.validation import optional_text, page_limit, page_offset, required_text

MAX_WORKORDER_TITLE_LENGTH = 200
MAX_WORKORDER_BRIEF_LENGTH = 500
MAX_WORKORDER_DESCRIPTION_LENGTH = 100_000
DEFAULT_WORKORDER_PAGE_SIZE = 20
MAX_WORKORDER_PAGE_SIZE = 100
MAX_HISTORY_PAGE_SIZE = 100

_WORKORDER_SELECT = """
    SELECT
        w.public_id,
        g.name AS group_name,
        g.shorthand AS group_shorthand,
        w.title,
        w.brief,
        w.description,
        w.kind,
        w.status,
        w.created_at,
        w.updated_at,
        (
            SELECT COUNT(*)
            FROM observations o
            WHERE o.workorder_id = w.id
        ) AS observation_count
    FROM workorders w
    JOIN groups g ON g.id = w.group_id
"""


class WorkorderRepository:
    """Create, retrieve, and update workorders."""

    def __init__(
        self,
        database: Database,
        *,
        clock: Callable[[], str] = utc_now,
    ) -> None:
        self._database = database
        self._clock = clock

    def create_workorder(
        self,
        group: str,
        title: str,
        brief: str,
        description: str | None = None,
        kind: WorkorderKind | str = WorkorderKind.TASK,
        status: WorkorderStatus | str = WorkorderStatus.OPEN,
    ) -> Workorder:
        """Create a workorder in a group."""

        group_identifier = required_text("group", group, 100)
        normalized_title = required_text("title", title, MAX_WORKORDER_TITLE_LENGTH)
        normalized_brief = required_text("brief", brief, MAX_WORKORDER_BRIEF_LENGTH)
        normalized_description = optional_text(
            "description",
            description,
            MAX_WORKORDER_DESCRIPTION_LENGTH,
        )
        kind_value = _coerce_kind(kind)
        status_value = _coerce_status(status)
        created_at = self._clock()

        connection = self._database.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            try:
                group_row = self._find_group_row(connection, group_identifier)
                number = int(group_row["next_workorder_number"])
                shorthand = str(group_row["shorthand"])
                public_id = f"{shorthand}-{number}"

                cursor = connection.execute(
                    """
                    INSERT INTO workorders (
                        public_id, group_id, number, title, brief, description,
                        kind, status, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        public_id,
                        int(group_row["id"]),
                        number,
                        normalized_title,
                        normalized_brief,
                        normalized_description,
                        kind_value.value,
                        status_value.value,
                        created_at,
                        created_at,
                    ),
                )
                workorder_id = cursor.lastrowid
                assert workorder_id is not None

                connection.execute(
                    """
                    UPDATE groups
                    SET next_workorder_number = ?
                    WHERE id = ?
                    """,
                    (number + 1, int(group_row["id"])),
                )

                append_history(
                    connection,
                    workorder_id,
                    action="created",
                    changes={
                        "title": {"from": None, "to": normalized_title},
                        "brief": {"from": None, "to": normalized_brief},
                        "description": {"from": None, "to": normalized_description},
                        "kind": {"from": None, "to": kind_value.value},
                        "status": {"from": None, "to": status_value.value},
                    },
                    created_at=created_at,
                )
                connection.commit()
            except sqlite3.IntegrityError as exc:
                connection.rollback()
                raise ConflictError(f"Could not create workorder '{title}': {exc}") from exc
            except Exception:
                connection.rollback()
                raise
        finally:
            connection.close()

        return self.get_workorder(public_id)

    def get_workorder(self, workorder_id: str) -> Workorder:
        """Return a workorder by public ID."""

        public_id = normalize_workorder_id(workorder_id)
        connection = self._database.connect()
        try:
            row = connection.execute(
                f"{_WORKORDER_SELECT} WHERE w.public_id = ?",
                (public_id,),
            ).fetchone()
        finally:
            connection.close()

        if row is None:
            raise NotFoundError(
                f"Workorder '{public_id}' was not found. "
                "Use listWorkorders to see available workorders."
            )
        return _row_to_workorder(row)

    def list_workorders(
        self,
        *,
        group: str | None = None,
        status: WorkorderStatus | str | None = None,
        kind: WorkorderKind | str | None = None,
        limit: int = DEFAULT_WORKORDER_PAGE_SIZE,
        offset: int = 0,
    ) -> WorkorderPage:
        """List workorders, newest activity first."""

        limit = page_limit(limit, MAX_WORKORDER_PAGE_SIZE)
        offset = page_offset(offset)
        status_value = _coerce_status(status) if status is not None else None
        kind_value = _coerce_kind(kind) if kind is not None else None

        connection = self._database.connect()
        try:
            clauses: list[str] = []
            parameters: list[Any] = []

            if group is not None:
                group_identifier = required_text("group", group, 100)
                group_row = self._find_group_row(connection, group_identifier)
                clauses.append("w.group_id = ?")
                parameters.append(int(group_row["id"]))

            if status_value is not None:
                clauses.append("w.status = ?")
                parameters.append(status_value.value)

            if kind_value is not None:
                clauses.append("w.kind = ?")
                parameters.append(kind_value.value)

            where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            total = int(
                connection.execute(
                    f"SELECT COUNT(*) FROM workorders w {where_sql}",
                    parameters,
                ).fetchone()[0]
            )
            rows = connection.execute(
                f"""
                {_WORKORDER_SELECT}
                {where_sql}
                ORDER BY w.updated_at DESC, w.id DESC
                LIMIT ? OFFSET ?
                """,
                (*parameters, limit, offset),
            ).fetchall()
        finally:
            connection.close()

        items = tuple(_row_to_summary(row) for row in rows)
        has_more = offset + len(items) < total
        next_offset = offset + len(items) if has_more else None
        return WorkorderPage(
            items=items,
            total=total,
            offset=offset,
            has_more=has_more,
            next_offset=next_offset,
        )

    def update_workorder(
        self,
        workorder_id: str,
        *,
        title: str | None = None,
        brief: str | None = None,
        description: str | None = None,
        kind: WorkorderKind | str | None = None,
        status: WorkorderStatus | str | None = None,
    ) -> Workorder:
        """Update workorder fields and append a history event.

        Omit a field to leave it unchanged. Pass an empty string as
        *description* to clear the description.
        """

        public_id = normalize_workorder_id(workorder_id)
        normalized_title = (
            required_text("title", title, MAX_WORKORDER_TITLE_LENGTH) if title is not None else None
        )
        normalized_brief = (
            required_text("brief", brief, MAX_WORKORDER_BRIEF_LENGTH) if brief is not None else None
        )
        normalized_description = (
            optional_text("description", description, MAX_WORKORDER_DESCRIPTION_LENGTH)
            if description is not None
            else None
        )
        kind_value = _coerce_kind(kind) if kind is not None else None
        status_value = _coerce_status(status) if status is not None else None

        connection = self._database.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    """
                    SELECT id, title, brief, description, kind, status
                    FROM workorders
                    WHERE public_id = ?
                    """,
                    (public_id,),
                ).fetchone()
                if row is None:
                    raise NotFoundError(
                        f"Workorder '{public_id}' was not found. "
                        "Use listWorkorders to see available workorders."
                    )

                changes: dict[str, Any] = {}
                _record_change(changes, "title", row["title"], normalized_title)
                _record_change(changes, "brief", row["brief"], normalized_brief)
                _record_change(
                    changes,
                    "description",
                    row["description"],
                    normalized_description,
                )
                _record_change(
                    changes,
                    "kind",
                    row["kind"],
                    kind_value.value if kind_value is not None else None,
                )
                _record_change(
                    changes,
                    "status",
                    row["status"],
                    status_value.value if status_value is not None else None,
                )

                if changes:
                    updated_at = self._clock()
                    assignments = ", ".join(f"{field} = ?" for field in changes)
                    values = [change["to"] for change in changes.values()]
                    connection.execute(
                        f"""
                        UPDATE workorders
                        SET {assignments}, updated_at = ?
                        WHERE id = ?
                        """,
                        (*values, updated_at, int(row["id"])),
                    )
                    append_history(
                        connection,
                        int(row["id"]),
                        action="updated",
                        changes=changes,
                        created_at=updated_at,
                    )

                connection.commit()
            except sqlite3.IntegrityError as exc:
                connection.rollback()
                raise ConflictError(f"Could not update workorder '{public_id}': {exc}") from exc
            except Exception:
                connection.rollback()
                raise
        finally:
            connection.close()

        return self.get_workorder(public_id)

    def get_workorder_history(
        self,
        workorder_id: str,
        *,
        limit: int = DEFAULT_WORKORDER_PAGE_SIZE,
        offset: int = 0,
    ) -> HistoryPage:
        """Return a workorder's immutable history, newest first."""

        public_id = normalize_workorder_id(workorder_id)
        limit = page_limit(limit, MAX_HISTORY_PAGE_SIZE)
        offset = page_offset(offset)

        connection = self._database.connect()
        try:
            workorder_row = connection.execute(
                "SELECT id FROM workorders WHERE public_id = ?",
                (public_id,),
            ).fetchone()
            if workorder_row is None:
                raise NotFoundError(
                    f"Workorder '{public_id}' was not found. "
                    "Use listWorkorders to see available workorders."
                )

            internal_id = int(workorder_row["id"])
            total = int(
                connection.execute(
                    "SELECT COUNT(*) FROM workorder_history WHERE workorder_id = ?",
                    (internal_id,),
                ).fetchone()[0]
            )
            rows = connection.execute(
                """
                SELECT sequence, action, changes_json, created_at
                FROM workorder_history
                WHERE workorder_id = ?
                ORDER BY sequence DESC
                LIMIT ? OFFSET ?
                """,
                (internal_id, limit, offset),
            ).fetchall()
        finally:
            connection.close()

        items = tuple(
            HistoryEntry(
                sequence=int(row["sequence"]),
                action=str(row["action"]),
                changes=json.loads(row["changes_json"]),
                created_at=str(row["created_at"]),
            )
            for row in rows
        )
        has_more = offset + len(items) < total
        next_offset = offset + len(items) if has_more else None
        return HistoryPage(
            items=items,
            total=total,
            offset=offset,
            has_more=has_more,
            next_offset=next_offset,
        )

    @staticmethod
    def _find_group_row(
        connection: sqlite3.Connection,
        identifier: str,
    ) -> sqlite3.Row:
        row = connection.execute(
            """
            SELECT id, shorthand, next_workorder_number
            FROM groups
            WHERE name_key = ? OR shorthand = ?
            LIMIT 1
            """,
            (identifier.casefold(), identifier.upper()),
        ).fetchone()
        if row is None:
            raise NotFoundError(
                f"Group '{identifier}' was not found. Use listGroups to see available groups."
            )
        return row


def _coerce_kind(value: WorkorderKind | str) -> WorkorderKind:
    try:
        return WorkorderKind(value)
    except ValueError as exc:
        allowed = ", ".join(kind.value for kind in WorkorderKind)
        raise ValidationError(f"kind must be one of: {allowed}.") from exc


def _coerce_status(value: WorkorderStatus | str) -> WorkorderStatus:
    try:
        return WorkorderStatus(value)
    except ValueError as exc:
        allowed = ", ".join(status.value for status in WorkorderStatus)
        raise ValidationError(f"status must be one of: {allowed}.") from exc


def _record_change(
    changes: dict[str, Any],
    field: str,
    old_value: Any,
    new_value: Any,
) -> None:
    if new_value is not None and old_value != new_value:
        changes[field] = {"from": old_value, "to": new_value}


def _row_to_summary(row: sqlite3.Row) -> WorkorderSummary:
    return WorkorderSummary(
        public_id=str(row["public_id"]),
        group_name=str(row["group_name"]),
        group_shorthand=str(row["group_shorthand"]),
        title=str(row["title"]),
        brief=str(row["brief"]),
        kind=WorkorderKind(row["kind"]),
        status=WorkorderStatus(row["status"]),
        updated_at=str(row["updated_at"]),
        observation_count=int(row["observation_count"]),
    )


def _row_to_workorder(row: sqlite3.Row) -> Workorder:
    return Workorder(
        public_id=str(row["public_id"]),
        group_name=str(row["group_name"]),
        group_shorthand=str(row["group_shorthand"]),
        title=str(row["title"]),
        brief=str(row["brief"]),
        description=str(row["description"]),
        kind=WorkorderKind(row["kind"]),
        status=WorkorderStatus(row["status"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        observation_count=int(row["observation_count"]),
    )
