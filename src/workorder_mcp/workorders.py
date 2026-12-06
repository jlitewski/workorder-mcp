"""Workorder storage operations."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from workorder_mcp.archive import require_group_active, require_workorder_active
from workorder_mcp.clock import utc_now
from workorder_mcp.db import Database
from workorder_mcp.errors import (
    ConflictError,
    NotFoundError,
    ValidationError,
    group_not_found,
    workorder_not_found,
)
from workorder_mcp.history import append_history
from workorder_mcp.identifiers import normalize_workorder_id
from workorder_mcp.links import (
    assert_not_blocked_for_completion,
    current_blocked_by,
    current_relates,
    insert_links,
    load_links,
    normalize_link_ids,
    replace_blocked_by,
    replace_relates,
)
from workorder_mcp.models import (
    CLOSED_STATUSES,
    ArchiveSource,
    HistoryEntry,
    HistoryPage,
    Workorder,
    WorkorderKind,
    WorkorderLinks,
    WorkorderPage,
    WorkorderSort,
    WorkorderStatus,
    WorkorderSummary,
)
from workorder_mcp.observations import MAX_OBSERVATION_LENGTH
from workorder_mcp.sentinels import UNSET, UnsetType
from workorder_mcp.tags import (
    TAG_SEPARATOR,
    current_tags,
    insert_tags,
    normalize_tags,
    parse_tags,
    replace_tags,
)
from workorder_mcp.validation import (
    optional_priority,
    optional_search_query,
    optional_text,
    optional_timestamp,
    page_limit,
    page_offset,
    required_text,
)

MAX_WORKORDER_TITLE_LENGTH = 200
MAX_WORKORDER_BRIEF_LENGTH = 500
MAX_WORKORDER_DESCRIPTION_LENGTH = 100_000
DEFAULT_WORKORDER_PAGE_SIZE = 20
MAX_WORKORDER_PAGE_SIZE = 100
MAX_HISTORY_PAGE_SIZE = 100
MAX_WORKORDER_BATCH_SIZE = 100


@dataclass(frozen=True, slots=True)
class WorkorderDraft:
    """Validated input for creating one workorder in a batch."""

    title: str
    brief: str
    description: str | None = None
    kind: WorkorderKind | str = WorkorderKind.TASK
    status: WorkorderStatus | str = WorkorderStatus.OPEN
    priority: int | None = None
    blocked_by: tuple[str, ...] = ()
    relates_to: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _NormalizedDraft:
    title: str
    brief: str
    description: str
    kind: WorkorderKind
    status: WorkorderStatus
    priority: int | None
    blocked_by: tuple[str, ...]
    relates_to: tuple[str, ...]
    tags: tuple[str, ...]


_WORKORDER_COLUMNS = f"""
    SELECT
        w.id AS internal_id,
        w.public_id,
        g.name AS group_name,
        g.shorthand AS group_shorthand,
        w.title,
        w.brief,
        w.description,
        w.kind,
        w.status,
        w.priority,
        w.closed_at,
        g.archived_at AS group_archived_at,
        COALESCE(w.archived_at, g.archived_at) AS archived_at,
        CASE
            WHEN w.archived_at IS NOT NULL THEN 'workorder'
            WHEN g.archived_at IS NOT NULL THEN 'group'
            ELSE NULL
        END AS archived_by,
        w.created_at,
        w.updated_at,
        (
            SELECT COUNT(*)
            FROM observations o
            WHERE o.workorder_id = w.id
        ) AS observation_count,
        COALESCE(
            (
                SELECT group_concat(tag, char({ord(TAG_SEPARATOR)}))
                FROM workorder_tags t
                WHERE t.workorder_id = w.id
            ),
            ''
        ) AS tags_concat
"""

_WORKORDER_FROM = """
    FROM workorders w
    JOIN groups g ON g.id = w.group_id
"""

_WORKORDER_SELECT = _WORKORDER_COLUMNS + _WORKORDER_FROM

_FTS_JOIN = " JOIN workorder_fts ON workorder_fts.rowid = w.id"

_MIN_FTS_TERM_LENGTH = 3
_FTS_TITLE_WEIGHT = 10.0
_FTS_BRIEF_WEIGHT = 5.0
_FTS_DESCRIPTION_WEIGHT = 1.0
_FTS_ORDER = (
    f"bm25(workorder_fts, {_FTS_TITLE_WEIGHT}, "
    f"{_FTS_BRIEF_WEIGHT}, {_FTS_DESCRIPTION_WEIGHT}) ASC, "
    "w.updated_at DESC, w.id DESC"
)

_ORDER_BY = {
    WorkorderSort.UPDATED: "w.updated_at DESC, w.id DESC",
    WorkorderSort.ID: "w.id ASC",
    WorkorderSort.PRIORITY: "w.priority IS NULL ASC, w.priority ASC, w.id ASC",
}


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
        priority: int | None = None,
        blocked_by: Sequence[str] | None = None,
        relates_to: Sequence[str] | None = None,
        tags: Sequence[str] | None = None,
    ) -> Workorder:
        """Create a workorder in a group."""

        return self.create_workorders(
            group,
            [
                WorkorderDraft(
                    title=title,
                    brief=brief,
                    description=description,
                    kind=kind,
                    status=status,
                    priority=priority,
                    blocked_by=tuple(blocked_by or ()),
                    relates_to=tuple(relates_to or ()),
                    tags=tuple(tags or ()),
                )
            ],
        )[0]

    def create_workorders(
        self,
        group: str,
        items: Sequence[WorkorderDraft],
    ) -> tuple[Workorder, ...]:
        """Create several workorders atomically, returning them in input order."""

        if not isinstance(items, Sequence) or isinstance(items, (str, bytes)):
            raise ValidationError("items must be a list of workorder inputs.")
        if not items:
            raise ValidationError("items must contain at least one workorder.")
        if len(items) > MAX_WORKORDER_BATCH_SIZE:
            raise ValidationError(
                f"items must contain at most {MAX_WORKORDER_BATCH_SIZE} workorders."
            )

        group_identifier = required_text("group", group, 100)
        normalized_items = tuple(_normalize_draft(item, index) for index, item in enumerate(items))
        created_at = self._clock()

        public_ids: list[str] = []
        connection = self._database.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            try:
                group_row = self._find_group_row(connection, group_identifier)
                require_group_active(
                    group_row,
                    action="creating workorders in it",
                )
                number = int(group_row["next_workorder_number"])
                shorthand = str(group_row["shorthand"])

                for item in normalized_items:
                    public_id = f"{shorthand}-{number}"
                    closed_at = created_at if _is_closed_status(item.status) else None
                    cursor = connection.execute(
                        """
                        INSERT INTO workorders (
                            public_id, group_id, number, title, brief, description,
                            kind, status, priority, closed_at, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            public_id,
                            int(group_row["id"]),
                            number,
                            item.title,
                            item.brief,
                            item.description,
                            item.kind.value,
                            item.status.value,
                            item.priority,
                            closed_at,
                            created_at,
                            created_at,
                        ),
                    )
                    workorder_id = cursor.lastrowid
                    assert workorder_id is not None

                    append_history(
                        connection,
                        workorder_id,
                        action="created",
                        changes={
                            "title": {"from": None, "to": item.title},
                            "brief": {"from": None, "to": item.brief},
                            "description": {"from": None, "to": item.description},
                            "kind": {"from": None, "to": item.kind.value},
                            "status": {"from": None, "to": item.status.value},
                            "priority": {"from": None, "to": item.priority},
                            "closed_at": {"from": None, "to": closed_at},
                            "blocked_by": {"from": None, "to": list(item.blocked_by)},
                            "relates_to": {"from": None, "to": list(item.relates_to)},
                            "tags": {"from": None, "to": list(item.tags)},
                        },
                        created_at=created_at,
                    )
                    insert_links(
                        connection,
                        workorder_id=workorder_id,
                        source_public_id=public_id,
                        blocked_by=item.blocked_by,
                        relates_to=item.relates_to,
                        created_at=created_at,
                    )
                    if item.status is WorkorderStatus.DONE:
                        assert_not_blocked_for_completion(
                            connection,
                            workorder_id=workorder_id,
                            public_id=public_id,
                            current_status=item.status,
                        )
                    insert_tags(
                        connection,
                        workorder_id=workorder_id,
                        tags=item.tags,
                        created_at=created_at,
                    )
                    public_ids.append(public_id)
                    number += 1

                connection.execute(
                    """
                    UPDATE groups
                    SET next_workorder_number = ?
                    WHERE id = ?
                    """,
                    (number, int(group_row["id"])),
                )
                connection.commit()
            except sqlite3.IntegrityError as exc:
                connection.rollback()
                raise ConflictError(f"Could not create workorders: {exc}") from exc
            except Exception:
                connection.rollback()
                raise
        finally:
            connection.close()

        return tuple(self.get_workorder(public_id) for public_id in public_ids)

    def get_workorder(self, workorder_id: str) -> Workorder:
        """Return a workorder by public ID."""

        public_id = normalize_workorder_id(workorder_id)
        connection = self._database.connect()
        try:
            row = connection.execute(
                f"{_WORKORDER_SELECT} WHERE w.public_id = ?",
                (public_id,),
            ).fetchone()
            links = (
                load_links(
                    connection,
                    int(row["internal_id"]),
                    source_status=WorkorderStatus(row["status"]),
                )
                if row is not None
                else None
            )
        finally:
            connection.close()

        if row is None or links is None:
            raise workorder_not_found(public_id)
        return _row_to_workorder(row, links)

    def list_workorders(
        self,
        *,
        group: str | None = None,
        status: WorkorderStatus | str | None = None,
        kind: WorkorderKind | str | None = None,
        query: str | None = None,
        tags: Sequence[str] | None = None,
        closed_after: str | None = None,
        closed_before: str | None = None,
        include_archived: bool = False,
        sort: WorkorderSort | str | None = None,
        limit: int = DEFAULT_WORKORDER_PAGE_SIZE,
        offset: int = 0,
    ) -> WorkorderPage:
        """List workorders in the requested order.

        *query* matches workorders whose title, brief, or description contain
        every whitespace-separated term as a case-insensitive literal
        substring, in any position. When *sort* is omitted, matching workorders
        are ranked by BM25 relevance; observations are not searched.
        *closed_after* and *closed_before* are inclusive ISO 8601 bounds on
        closed_at and only match closed workorders.
        """

        limit = page_limit(limit, MAX_WORKORDER_PAGE_SIZE)
        offset = page_offset(offset)
        status_value = _coerce_status(status) if status is not None else None
        kind_value = _coerce_kind(kind) if kind is not None else None
        query_value = optional_search_query(query)
        fts_terms, literal_terms = _search_terms(query_value)
        fts_query = _fts_match(fts_terms) if fts_terms else None
        sort_value = _resolve_sort(sort, query_value, fts_terms)
        tags_value = normalize_tags(tags, field="tags")
        closed_after_value = optional_timestamp(closed_after, field="closed_after")
        closed_before_value = optional_timestamp(closed_before, field="closed_before")

        connection = self._database.connect()
        try:
            clauses: list[str] = []
            parameters: list[Any] = []
            from_sql = _WORKORDER_FROM
            if fts_query is not None:
                from_sql += _FTS_JOIN

            if not include_archived:
                clauses.append("COALESCE(w.archived_at, g.archived_at) IS NULL")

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

            literal_patterns = list(literal_terms)
            if query_value is not None and fts_query is None and not literal_patterns:
                # The query has no searchable terms, for example "%%%"; keep the
                # whole query as one literal substring filter.
                literal_patterns.append(query_value)
            if fts_query is not None:
                clauses.append("workorder_fts MATCH ?")
                parameters.append(fts_query)
            for pattern in literal_patterns:
                lowered = pattern.lower()
                clauses.append(
                    "("
                    "instr(lower(w.title), ?) > 0 "
                    "OR instr(lower(w.brief), ?) > 0 "
                    "OR instr(lower(w.description), ?) > 0"
                    ")"
                )
                parameters.extend([lowered, lowered, lowered])

            for tag in tags_value:
                clauses.append(
                    "EXISTS ("
                    "SELECT 1 FROM workorder_tags t "
                    "WHERE t.workorder_id = w.id AND t.tag = ?"
                    ")"
                )
                parameters.append(tag)

            if closed_after_value is not None:
                clauses.append("w.closed_at IS NOT NULL AND w.closed_at >= ?")
                parameters.append(closed_after_value)
            if closed_before_value is not None:
                clauses.append("w.closed_at IS NOT NULL AND w.closed_at <= ?")
                parameters.append(closed_before_value)

            where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            # _resolve_sort only returns RELEVANCE when fts_query is set, so the
            # FTS join is always present for the bm25() ordering below.
            order_sql = (
                _FTS_ORDER if sort_value is WorkorderSort.RELEVANCE else _ORDER_BY[sort_value]
            )
            total = int(
                connection.execute(
                    f"""
                    SELECT COUNT(*)
                    {from_sql}
                    {where_sql}
                    """,
                    parameters,
                ).fetchone()[0]
            )
            rows = connection.execute(
                f"""
                {_WORKORDER_COLUMNS}
                {from_sql}
                {where_sql}
                ORDER BY {order_sql}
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
        priority: int | UnsetType | None = UNSET,
        blocked_by: Sequence[str] | UnsetType | None = UNSET,
        relates_to: Sequence[str] | UnsetType | None = UNSET,
        tags: Sequence[str] | UnsetType | None = UNSET,
    ) -> Workorder:
        """Update workorder fields and append a history event.

        Omit a field to leave it unchanged. Pass an empty string as
        *description* to clear the description. Pass ``None`` as *priority*
        to clear it.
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
        priority_value = (
            optional_priority(priority) if not isinstance(priority, UnsetType) else UNSET
        )
        blocked_by_value = (
            normalize_link_ids(blocked_by, field="blocked_by")
            if not isinstance(blocked_by, UnsetType)
            else UNSET
        )
        relates_to_value = (
            normalize_link_ids(relates_to, field="relates_to")
            if not isinstance(relates_to, UnsetType)
            else UNSET
        )
        tags_value = (
            normalize_tags(tags, field="tags") if not isinstance(tags, UnsetType) else UNSET
        )

        connection = self._database.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    """
                    SELECT
                        id, title, brief, description, kind, status, priority,
                        closed_at
                    FROM workorders
                    WHERE public_id = ?
                    """,
                    (public_id,),
                ).fetchone()
                if row is None:
                    raise workorder_not_found(public_id)
                require_workorder_active(connection, public_id)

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
                if not isinstance(priority_value, UnsetType) and priority_value != row["priority"]:
                    changes["priority"] = {"from": row["priority"], "to": priority_value}

                internal_id = int(row["id"])
                if not isinstance(blocked_by_value, UnsetType):
                    current = list(current_blocked_by(connection, internal_id))
                    if current != list(blocked_by_value):
                        changes["blocked_by"] = {
                            "from": current,
                            "to": list(blocked_by_value),
                        }
                if not isinstance(relates_to_value, UnsetType):
                    current = list(current_relates(connection, internal_id))
                    if current != list(relates_to_value):
                        changes["relates_to"] = {
                            "from": current,
                            "to": list(relates_to_value),
                        }
                if not isinstance(tags_value, UnsetType):
                    current = list(current_tags(connection, internal_id))
                    if current != list(tags_value):
                        changes["tags"] = {
                            "from": current,
                            "to": list(tags_value),
                        }

                if changes:
                    updated_at = self._clock()
                    if status_value is not None and status_value is not WorkorderStatus(
                        row["status"]
                    ):
                        new_closed_at = updated_at if _is_closed_status(status_value) else None
                        if new_closed_at != row["closed_at"]:
                            changes["closed_at"] = {
                                "from": row["closed_at"],
                                "to": new_closed_at,
                            }
                    scalar_changes = {
                        field: change
                        for field, change in changes.items()
                        if field not in {"blocked_by", "relates_to", "tags"}
                    }
                    if scalar_changes:
                        assignments = ", ".join(f"{field} = ?" for field in scalar_changes)
                        values = [change["to"] for change in scalar_changes.values()]
                        connection.execute(
                            f"""
                            UPDATE workorders
                            SET {assignments}, updated_at = ?
                            WHERE id = ?
                            """,
                            (*values, updated_at, internal_id),
                        )
                    else:
                        connection.execute(
                            "UPDATE workorders SET updated_at = ? WHERE id = ?",
                            (updated_at, internal_id),
                        )

                    if not isinstance(blocked_by_value, UnsetType):
                        replace_blocked_by(
                            connection,
                            workorder_id=internal_id,
                            source_public_id=public_id,
                            blocked_by=blocked_by_value,
                            created_at=updated_at,
                        )
                    if not isinstance(relates_to_value, UnsetType):
                        replace_relates(
                            connection,
                            workorder_id=internal_id,
                            source_public_id=public_id,
                            relates_to=relates_to_value,
                            created_at=updated_at,
                        )
                    if not isinstance(tags_value, UnsetType):
                        replace_tags(
                            connection,
                            workorder_id=internal_id,
                            tags=tags_value,
                            created_at=updated_at,
                        )

                    final_status = (
                        status_value if status_value is not None else WorkorderStatus(row["status"])
                    )
                    status_touched = (
                        status_value is not None and status_value.value != row["status"]
                    )
                    links_changed = "blocked_by" in changes
                    if final_status is WorkorderStatus.DONE and (status_touched or links_changed):
                        assert_not_blocked_for_completion(
                            connection,
                            workorder_id=internal_id,
                            public_id=public_id,
                            current_status=WorkorderStatus(row["status"]),
                        )

                    append_history(
                        connection,
                        internal_id,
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

    def set_workorder_archived(self, workorder_id: str, archived: bool) -> Workorder:
        """Archive or restore a workorder without deleting its history."""

        public_id = normalize_workorder_id(workorder_id)
        connection = self._database.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    """
                    SELECT
                        w.id,
                        w.archived_at,
                        g.name AS group_name,
                        g.archived_at AS group_archived_at
                    FROM workorders w
                    JOIN groups g ON g.id = w.group_id
                    WHERE w.public_id = ?
                    """,
                    (public_id,),
                ).fetchone()
                if row is None:
                    raise workorder_not_found(public_id)
                if not archived and row["group_archived_at"] is not None:
                    group_name = str(row["group_name"])
                    raise ConflictError(
                        f"Group '{group_name}' is archived; restore it with "
                        f"archiveGroup(name_or_shorthand='{group_name}', archived=False) "
                        f"before restoring its workorders."
                    )
                current = row["archived_at"]
                if (current is not None) != archived:
                    connection.execute(
                        "UPDATE workorders SET archived_at = ? WHERE id = ?",
                        (self._clock() if archived else None, int(row["id"])),
                    )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        finally:
            connection.close()

        return self.get_workorder(public_id)

    def complete_workorder(
        self,
        workorder_id: str,
        *,
        observation: str | None = None,
        related_workorder_id: str | None = None,
    ) -> Workorder:
        """Mark a workorder done and optionally attach evidence atomically."""

        public_id = normalize_workorder_id(workorder_id)
        normalized_observation = (
            required_text("observation", observation, MAX_OBSERVATION_LENGTH)
            if observation is not None
            else None
        )
        related_id = (
            normalize_workorder_id(related_workorder_id)
            if related_workorder_id is not None
            else None
        )
        now = self._clock()

        connection = self._database.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT id, status FROM workorders WHERE public_id = ?",
                    (public_id,),
                ).fetchone()
                if row is None:
                    raise workorder_not_found(public_id)
                require_workorder_active(connection, public_id)

                internal_id = int(row["id"])
                current_status = str(row["status"])
                if current_status == WorkorderStatus.DONE.value:
                    raise ConflictError(
                        f"Workorder '{public_id}' is already done. "
                        "Use addObservation to attach further context."
                    )
                if current_status == WorkorderStatus.CANCELLED.value:
                    raise ConflictError(
                        f"Workorder '{public_id}' is cancelled and cannot be completed. "
                        "Reopen it with updateWorkorder before completing it."
                    )
                assert_not_blocked_for_completion(
                    connection,
                    workorder_id=internal_id,
                    public_id=public_id,
                    current_status=WorkorderStatus(current_status),
                )

                related_internal_id: int | None = None
                if related_id is not None:
                    related_row = connection.execute(
                        "SELECT id FROM workorders WHERE public_id = ?",
                        (related_id,),
                    ).fetchone()
                    if related_row is None:
                        raise NotFoundError(f"Related workorder '{related_id}' was not found.")
                    related_internal_id = int(related_row["id"])
                    if related_internal_id == internal_id:
                        raise ValidationError("An observation cannot reference its own workorder.")

                connection.execute(
                    """
                    UPDATE workorders
                    SET status = ?, closed_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (WorkorderStatus.DONE.value, now, now, internal_id),
                )
                append_history(
                    connection,
                    internal_id,
                    action="updated",
                    changes={
                        "status": {
                            "from": current_status,
                            "to": WorkorderStatus.DONE.value,
                        },
                        "closed_at": {"from": None, "to": now},
                    },
                    created_at=now,
                )

                if normalized_observation is not None:
                    cursor = connection.execute(
                        """
                        INSERT INTO observations (
                            workorder_id, related_workorder_id, observation,
                            created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?)
                        """,
                        (
                            internal_id,
                            related_internal_id,
                            normalized_observation,
                            now,
                            now,
                        ),
                    )
                    observation_id = cursor.lastrowid
                    assert observation_id is not None
                    append_history(
                        connection,
                        internal_id,
                        action="observation_added",
                        changes={"observation_id": observation_id},
                        created_at=now,
                    )

                connection.commit()
            except sqlite3.IntegrityError as exc:
                connection.rollback()
                raise ConflictError(f"Could not complete workorder '{public_id}': {exc}") from exc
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
                raise workorder_not_found(public_id)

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
            SELECT id, name, shorthand, archived_at, next_workorder_number
            FROM groups
            WHERE name_key = ? OR shorthand = ?
            LIMIT 1
            """,
            (identifier.casefold(), identifier.upper()),
        ).fetchone()
        if row is None:
            raise group_not_found(identifier)
        return row


def _normalize_draft(item: WorkorderDraft, index: int) -> _NormalizedDraft:
    if not isinstance(item, WorkorderDraft):
        raise ValidationError("each item must be a workorder input.")
    prefix = f"items[{index}]"
    return _NormalizedDraft(
        title=required_text(
            f"{prefix}.title",
            item.title,
            MAX_WORKORDER_TITLE_LENGTH,
        ),
        brief=required_text(
            f"{prefix}.brief",
            item.brief,
            MAX_WORKORDER_BRIEF_LENGTH,
        ),
        description=optional_text(
            f"{prefix}.description",
            item.description,
            MAX_WORKORDER_DESCRIPTION_LENGTH,
        ),
        kind=_coerce_kind(item.kind, field=f"{prefix}.kind"),
        status=_coerce_status(item.status, field=f"{prefix}.status"),
        priority=optional_priority(item.priority, field=f"{prefix}.priority"),
        blocked_by=normalize_link_ids(
            item.blocked_by,
            field=f"{prefix}.blocked_by",
        ),
        relates_to=normalize_link_ids(
            item.relates_to,
            field=f"{prefix}.relates_to",
        ),
        tags=normalize_tags(item.tags, field=f"{prefix}.tags"),
    )


def _coerce_kind(
    value: WorkorderKind | str,
    *,
    field: str = "kind",
) -> WorkorderKind:
    try:
        return WorkorderKind(value)
    except ValueError as exc:
        allowed = ", ".join(kind.value for kind in WorkorderKind)
        raise ValidationError(f"{field} must be one of: {allowed}.") from exc


def _coerce_status(
    value: WorkorderStatus | str,
    *,
    field: str = "status",
) -> WorkorderStatus:
    try:
        return WorkorderStatus(value)
    except ValueError as exc:
        allowed = ", ".join(status.value for status in WorkorderStatus)
        raise ValidationError(f"{field} must be one of: {allowed}.") from exc


def _is_closed_status(value: WorkorderStatus) -> bool:
    return value in CLOSED_STATUSES


def _search_terms(
    query: str | None,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Split a query into ranked FTS terms and short literal terms.

    Terms are whitespace-separated with non-alphanumeric edges stripped, so
    prose punctuation does not break matching. Terms of at least
    ``_MIN_FTS_TERM_LENGTH`` characters are matched through FTS5 and drive
    ranking; shorter terms must still appear literally and only filter.
    """

    if query is None:
        return (), ()
    fts_terms: list[str] = []
    literal_terms: list[str] = []
    for token in query.split():
        term = _strip_term_edges(token)
        if not term:
            continue
        if len(term) >= _MIN_FTS_TERM_LENGTH:
            fts_terms.append(term)
        else:
            literal_terms.append(term)
    return tuple(dict.fromkeys(fts_terms)), tuple(dict.fromkeys(literal_terms))


def _strip_term_edges(token: str) -> str:
    """Strip non-alphanumeric characters from both ends of a query term."""

    start = 0
    end = len(token)
    while start < end and not token[start].isalnum():
        start += 1
    while end > start and not token[end - 1].isalnum():
        end -= 1
    return token[start:end]


def _quote_fts_term(term: str) -> str:
    """Quote a term so FTS5 treats it as a literal phrase, not syntax."""

    return '"' + term.replace('"', '""') + '"'


def _fts_match(terms: Sequence[str]) -> str:
    """Join terms into an FTS5 AND query of literal phrases."""

    return " AND ".join(_quote_fts_term(term) for term in terms)


def _resolve_sort(
    sort: WorkorderSort | str | None,
    query_value: str | None,
    fts_terms: tuple[str, ...],
) -> WorkorderSort:
    if sort is None:
        return WorkorderSort.RELEVANCE if fts_terms else WorkorderSort.UPDATED

    value = _coerce_sort(sort)
    if value is WorkorderSort.RELEVANCE:
        if query_value is None:
            raise ValidationError("sort 'relevance' requires a query.")
        if not fts_terms:
            raise ValidationError(
                "sort 'relevance' requires a query with at least one term of "
                f"at least {_MIN_FTS_TERM_LENGTH} characters."
            )
    return value


def _coerce_sort(value: WorkorderSort | str) -> WorkorderSort:
    try:
        return WorkorderSort(value)
    except ValueError as exc:
        allowed = ", ".join(sort.value for sort in WorkorderSort)
        raise ValidationError(f"sort must be one of: {allowed}.") from exc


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
        priority=int(row["priority"]) if row["priority"] is not None else None,
        updated_at=str(row["updated_at"]),
        closed_at=str(row["closed_at"]) if row["closed_at"] is not None else None,
        archived_at=str(row["archived_at"]) if row["archived_at"] is not None else None,
        archived_by=(ArchiveSource(row["archived_by"]) if row["archived_by"] is not None else None),
        group_archived_at=(
            str(row["group_archived_at"]) if row["group_archived_at"] is not None else None
        ),
        observation_count=int(row["observation_count"]),
        tags=parse_tags(row["tags_concat"]),
    )


def _row_to_workorder(row: sqlite3.Row, links: WorkorderLinks) -> Workorder:
    return Workorder(
        public_id=str(row["public_id"]),
        group_name=str(row["group_name"]),
        group_shorthand=str(row["group_shorthand"]),
        title=str(row["title"]),
        brief=str(row["brief"]),
        description=str(row["description"]),
        kind=WorkorderKind(row["kind"]),
        status=WorkorderStatus(row["status"]),
        priority=int(row["priority"]) if row["priority"] is not None else None,
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        closed_at=str(row["closed_at"]) if row["closed_at"] is not None else None,
        archived_at=str(row["archived_at"]) if row["archived_at"] is not None else None,
        archived_by=(ArchiveSource(row["archived_by"]) if row["archived_by"] is not None else None),
        group_archived_at=(
            str(row["group_archived_at"]) if row["group_archived_at"] is not None else None
        ),
        observation_count=int(row["observation_count"]),
        tags=parse_tags(row["tags_concat"]),
        links=links,
    )
