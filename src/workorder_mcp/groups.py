"""Group storage operations."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable

from workorder_mcp.archive import require_group_active
from workorder_mcp.clock import utc_now
from workorder_mcp.db import Database
from workorder_mcp.errors import ConflictError, NotFoundError
from workorder_mcp.models import Group, GroupPage
from workorder_mcp.shorthand import index_to_shorthand
from workorder_mcp.validation import (
    optional_search_query,
    optional_text,
    page_limit,
    page_offset,
    required_text,
)

MAX_GROUP_NAME_LENGTH = 100
MAX_GROUP_BRIEF_LENGTH = 500
MAX_GROUP_DESCRIPTION_LENGTH = 100_000
DEFAULT_GROUP_PAGE_SIZE = 50
MAX_GROUP_PAGE_SIZE = 100

_GROUP_COLUMNS = """
    id, name, shorthand, brief, description, created_at, archived_at
"""


class GroupRepository:
    """Create and retrieve workorder groups."""

    def __init__(
        self,
        database: Database,
        *,
        clock: Callable[[], str] = utc_now,
    ) -> None:
        self._database = database
        self._clock = clock

    def create_group(
        self,
        name: str,
        brief: str,
        description: str | None = None,
    ) -> Group:
        """Create a group and allocate its shorthand."""

        normalized_name = required_text("name", name, MAX_GROUP_NAME_LENGTH)
        normalized_brief = required_text("brief", brief, MAX_GROUP_BRIEF_LENGTH)
        normalized_description = optional_text(
            "description",
            description,
            MAX_GROUP_DESCRIPTION_LENGTH,
        )
        name_key = normalized_name.casefold()
        created_at = self._clock()

        connection = self._database.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            try:
                self._ensure_name_available(connection, normalized_name, name_key)
                shorthand_index, shorthand = _allocate_shorthand(connection)
                cursor = connection.execute(
                    """
                    INSERT INTO groups (
                        name, name_key, shorthand, shorthand_index, brief,
                        description, next_workorder_number, created_at, archived_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 1, ?, NULL)
                    """,
                    (
                        normalized_name,
                        name_key,
                        shorthand,
                        shorthand_index,
                        normalized_brief,
                        normalized_description,
                        created_at,
                    ),
                )
                group_id = cursor.lastrowid
                assert group_id is not None
                connection.commit()
            except sqlite3.IntegrityError as exc:
                connection.rollback()
                raise ConflictError(f"Could not create group '{normalized_name}': {exc}") from exc
            except Exception:
                connection.rollback()
                raise
        finally:
            connection.close()

        return Group(
            id=group_id,
            name=normalized_name,
            shorthand=shorthand,
            brief=normalized_brief,
            description=normalized_description,
            created_at=created_at,
            archived_at=None,
        )

    def get_group(self, name_or_shorthand: str) -> Group:
        """Find a group by name or shorthand."""

        identifier = required_text(
            "name or shorthand",
            name_or_shorthand,
            MAX_GROUP_NAME_LENGTH,
        )
        connection = self._database.connect()
        try:
            row = connection.execute(
                f"""
                SELECT {_GROUP_COLUMNS}
                FROM groups
                WHERE name_key = ? OR shorthand = ?
                LIMIT 1
                """,
                (identifier.casefold(), identifier.upper()),
            ).fetchone()
        finally:
            connection.close()

        if row is None:
            raise NotFoundError(
                f"Group '{identifier}' was not found. Use listGroups to see available groups."
            )
        return _row_to_group(row)

    def get_group_brief(self, name_or_shorthand: str) -> str:
        """Return a group's brief."""

        return self.get_group(name_or_shorthand).brief

    def get_group_description(self, name_or_shorthand: str) -> str:
        """Return a group's long description, or an empty string."""

        return self.get_group(name_or_shorthand).description

    def update_group(
        self,
        name_or_shorthand: str,
        *,
        name: str | None = None,
        brief: str | None = None,
        description: str | None = None,
    ) -> Group:
        """Update group fields.

        Omit a field to leave it unchanged. Pass an empty string as
        *description* to clear the description.
        """

        identifier = required_text(
            "name or shorthand",
            name_or_shorthand,
            MAX_GROUP_NAME_LENGTH,
        )
        normalized_name = (
            required_text("name", name, MAX_GROUP_NAME_LENGTH) if name is not None else None
        )
        normalized_brief = (
            required_text("brief", brief, MAX_GROUP_BRIEF_LENGTH) if brief is not None else None
        )
        normalized_description = (
            optional_text("description", description, MAX_GROUP_DESCRIPTION_LENGTH)
            if description is not None
            else None
        )

        connection = self._database.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT id, name, shorthand, archived_at "
                    "FROM groups WHERE name_key = ? OR shorthand = ?",
                    (identifier.casefold(), identifier.upper()),
                ).fetchone()
                if row is None:
                    raise NotFoundError(
                        f"Group '{identifier}' was not found. "
                        "Use listGroups to see available groups."
                    )
                require_group_active(row, action="updating it")

                group_id = int(row["id"])
                assignments: list[str] = []
                values: list[object] = []
                if normalized_name is not None:
                    name_key = normalized_name.casefold()
                    self._ensure_name_available(
                        connection,
                        normalized_name,
                        name_key,
                        exclude_id=group_id,
                    )
                    assignments.extend(["name = ?", "name_key = ?"])
                    values.extend([normalized_name, name_key])
                if normalized_brief is not None:
                    assignments.append("brief = ?")
                    values.append(normalized_brief)
                if normalized_description is not None:
                    assignments.append("description = ?")
                    values.append(normalized_description)

                if assignments:
                    connection.execute(
                        f"UPDATE groups SET {', '.join(assignments)} WHERE id = ?",
                        (*values, group_id),
                    )
                connection.commit()
                shorthand = str(row["shorthand"])
            except sqlite3.IntegrityError as exc:
                connection.rollback()
                raise ConflictError(
                    f"Could not update group '{identifier}': {exc}"
                ) from exc
            except Exception:
                connection.rollback()
                raise
        finally:
            connection.close()

        return self.get_group(shorthand)

    def set_group_archived(
        self,
        name_or_shorthand: str,
        archived: bool,
    ) -> Group:
        """Archive or restore a group without deleting its workorders."""

        identifier = required_text(
            "name or shorthand",
            name_or_shorthand,
            MAX_GROUP_NAME_LENGTH,
        )
        connection = self._database.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT id, shorthand, archived_at FROM groups "
                    "WHERE name_key = ? OR shorthand = ?",
                    (identifier.casefold(), identifier.upper()),
                ).fetchone()
                if row is None:
                    raise NotFoundError(
                        f"Group '{identifier}' was not found. "
                        "Use listGroups to see available groups."
                    )
                current = row["archived_at"]
                if (current is not None) != archived:
                    connection.execute(
                        "UPDATE groups SET archived_at = ? WHERE id = ?",
                        (self._clock() if archived else None, int(row["id"])),
                    )
                connection.commit()
                shorthand = str(row["shorthand"])
            except Exception:
                connection.rollback()
                raise
        finally:
            connection.close()

        return self.get_group(shorthand)

    def list_groups(
        self,
        *,
        query: str | None = None,
        include_archived: bool = False,
        limit: int = DEFAULT_GROUP_PAGE_SIZE,
        offset: int = 0,
    ) -> GroupPage:
        """List groups in shorthand order.

        *query* is a case-insensitive ASCII substring match against name,
        brief, and description. Archived groups are excluded unless
        *include_archived* is true.
        """

        limit = page_limit(limit, MAX_GROUP_PAGE_SIZE)
        offset = page_offset(offset)
        query_value = optional_search_query(query)

        clauses: list[str] = []
        parameters: list[object] = []
        if not include_archived:
            clauses.append("archived_at IS NULL")
        if query_value is not None:
            pattern = query_value.lower()
            clauses.append(
                "("
                "instr(lower(name), ?) > 0 "
                "OR instr(lower(brief), ?) > 0 "
                "OR instr(lower(description), ?) > 0"
                ")"
            )
            parameters.extend([pattern, pattern, pattern])
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        connection = self._database.connect()
        try:
            total = int(
                connection.execute(
                    f"SELECT COUNT(*) FROM groups {where_sql}",
                    parameters,
                ).fetchone()[0]
            )
            rows = connection.execute(
                f"""
                SELECT {_GROUP_COLUMNS}
                FROM groups
                {where_sql}
                ORDER BY shorthand_index ASC
                LIMIT ? OFFSET ?
                """,
                (*parameters, limit, offset),
            ).fetchall()
        finally:
            connection.close()

        items = tuple(_row_to_group(row) for row in rows)
        has_more = offset + len(items) < total
        next_offset = offset + len(items) if has_more else None
        return GroupPage(
            items=items,
            total=total,
            offset=offset,
            has_more=has_more,
            next_offset=next_offset,
        )

    @staticmethod
    def _ensure_name_available(
        connection: sqlite3.Connection,
        name: str,
        name_key: str,
        *,
        exclude_id: int | None = None,
    ) -> None:
        if exclude_id is None:
            name_taken = connection.execute(
                "SELECT 1 FROM groups WHERE name_key = ?",
                (name_key,),
            ).fetchone()
            shorthand_taken = connection.execute(
                "SELECT 1 FROM groups WHERE shorthand = ?",
                (name.upper(),),
            ).fetchone()
        else:
            name_taken = connection.execute(
                "SELECT 1 FROM groups WHERE name_key = ? AND id <> ?",
                (name_key, exclude_id),
            ).fetchone()
            shorthand_taken = connection.execute(
                "SELECT 1 FROM groups WHERE shorthand = ? AND id <> ?",
                (name.upper(), exclude_id),
            ).fetchone()

        if name_taken:
            raise ConflictError(f"A group named '{name}' already exists.")
        if shorthand_taken:
            raise ConflictError(f"The group name '{name}' is reserved by an existing shorthand.")


def _allocate_shorthand(connection: sqlite3.Connection) -> tuple[int, str]:
    """Return the next shorthand, skipping names already used by other groups."""

    row = connection.execute("SELECT COALESCE(MAX(shorthand_index), 0) FROM groups").fetchone()
    index = int(row[0]) + 1

    while True:
        shorthand = index_to_shorthand(index)
        # A group may have the same name as its own shorthand. Collisions with
        # other groups are what must be avoided.
        if not connection.execute(
            "SELECT 1 FROM groups WHERE name_key = ?",
            (shorthand.casefold(),),
        ).fetchone():
            return index, shorthand
        index += 1


def _row_to_group(row: sqlite3.Row) -> Group:
    return Group(
        id=int(row["id"]),
        name=str(row["name"]),
        shorthand=str(row["shorthand"]),
        brief=str(row["brief"]),
        description=str(row["description"]),
        created_at=str(row["created_at"]),
        archived_at=str(row["archived_at"]) if row["archived_at"] is not None else None,
    )
