"""Observation storage operations."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable

from workorder_mcp.archive import require_workorder_active
from workorder_mcp.clock import utc_now
from workorder_mcp.db import Database
from workorder_mcp.errors import ConflictError, NotFoundError, ValidationError
from workorder_mcp.history import append_history
from workorder_mcp.identifiers import normalize_workorder_id
from workorder_mcp.models import Observation, ObservationPage
from workorder_mcp.sentinels import UNSET, UnsetType
from workorder_mcp.validation import (
    SQLITE_MAX_INT,
    page_limit,
    page_offset,
    required_text,
)

MAX_OBSERVATION_LENGTH = 20_000
DEFAULT_OBSERVATION_PAGE_SIZE = 20
MAX_OBSERVATION_PAGE_SIZE = 100

_OBSERVATION_SELECT = """
    SELECT
        o.id,
        w.public_id AS workorder_id,
        rw.public_id AS related_workorder_id,
        o.observation,
        o.created_at,
        o.updated_at
    FROM observations o
    JOIN workorders w ON w.id = o.workorder_id
    LEFT JOIN workorders rw ON rw.id = o.related_workorder_id
"""


class ObservationRepository:
    """Create, edit, and list workorder observations."""

    def __init__(
        self,
        database: Database,
        *,
        clock: Callable[[], str] = utc_now,
    ) -> None:
        self._database = database
        self._clock = clock

    def add_observation(
        self,
        workorder_id: str,
        observation: str,
        related_workorder_id: str | None = None,
    ) -> Observation:
        """Append an observation to a workorder."""

        target_id = normalize_workorder_id(workorder_id)
        normalized_observation = required_text(
            "observation",
            observation,
            MAX_OBSERVATION_LENGTH,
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
                target_internal_id = _require_workorder(
                    connection,
                    target_id,
                    role="Workorder",
                )
                require_workorder_active(connection, target_id)
                related_internal_id: int | None = None
                if related_id is not None:
                    related_internal_id = _require_workorder(
                        connection,
                        related_id,
                        role="Related workorder",
                    )
                    if related_internal_id == target_internal_id:
                        raise ValidationError("An observation cannot reference its own workorder.")

                cursor = connection.execute(
                    """
                    INSERT INTO observations (
                        workorder_id, related_workorder_id, observation,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        target_internal_id,
                        related_internal_id,
                        normalized_observation,
                        now,
                        now,
                    ),
                )
                observation_id = cursor.lastrowid
                assert observation_id is not None

                connection.execute(
                    "UPDATE workorders SET updated_at = ? WHERE id = ?",
                    (now, target_internal_id),
                )
                append_history(
                    connection,
                    target_internal_id,
                    action="observation_added",
                    changes={"observation_id": observation_id},
                    created_at=now,
                )
                connection.commit()
            except sqlite3.IntegrityError as exc:
                connection.rollback()
                raise ConflictError(f"Could not add observation to '{target_id}': {exc}") from exc
            except Exception:
                connection.rollback()
                raise
        finally:
            connection.close()

        return self._get_observation(observation_id)

    def update_observation(
        self,
        observation_id: int,
        *,
        observation: str | None = None,
        related_workorder_id: str | UnsetType | None = UNSET,
    ) -> Observation:
        """Update observation text or its related workorder link.

        Omit *related_workorder_id* to leave the link unchanged. Pass ``None``
        to clear it.
        """

        normalized_id = _validate_observation_id(observation_id)
        normalized_observation = (
            required_text("observation", observation, MAX_OBSERVATION_LENGTH)
            if observation is not None
            else None
        )
        related_provided = not isinstance(related_workorder_id, UnsetType)
        related_public_id = (
            normalize_workorder_id(related_workorder_id)
            if related_provided and related_workorder_id is not None
            else None
        )

        connection = self._database.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    """
                    SELECT
                        o.id,
                        o.workorder_id,
                        o.related_workorder_id,
                        o.observation,
                        w.public_id AS workorder_public_id
                    FROM observations o
                    JOIN workorders w ON w.id = o.workorder_id
                    WHERE o.id = ?
                    """,
                    (normalized_id,),
                ).fetchone()
                if row is None:
                    raise NotFoundError(f"Observation '{normalized_id}' was not found.")
                require_workorder_active(connection, str(row["workorder_public_id"]))

                target_internal_id = int(row["workorder_id"])
                new_observation = str(row["observation"])
                new_related_internal_id = row["related_workorder_id"]
                changed_fields: list[str] = []

                if normalized_observation is not None and normalized_observation != new_observation:
                    new_observation = normalized_observation
                    changed_fields.append("observation")

                if related_provided:
                    if related_public_id is None:
                        if new_related_internal_id is not None:
                            new_related_internal_id = None
                            changed_fields.append("related_workorder_id")
                    else:
                        related_internal_id = _require_workorder(
                            connection,
                            related_public_id,
                            role="Related workorder",
                        )
                        if related_internal_id == target_internal_id:
                            raise ValidationError(
                                "An observation cannot reference its own workorder."
                            )
                        if related_internal_id != new_related_internal_id:
                            new_related_internal_id = related_internal_id
                            changed_fields.append("related_workorder_id")

                if changed_fields:
                    now = self._clock()
                    connection.execute(
                        """
                        UPDATE observations
                        SET observation = ?, related_workorder_id = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            new_observation,
                            new_related_internal_id,
                            now,
                            normalized_id,
                        ),
                    )
                    connection.execute(
                        "UPDATE workorders SET updated_at = ? WHERE id = ?",
                        (now, target_internal_id),
                    )
                    append_history(
                        connection,
                        target_internal_id,
                        action="observation_updated",
                        changes={
                            "observation_id": normalized_id,
                            "fields": sorted(changed_fields),
                        },
                        created_at=now,
                    )

                connection.commit()
            except sqlite3.IntegrityError as exc:
                connection.rollback()
                raise ConflictError(
                    f"Could not update observation '{normalized_id}': {exc}"
                ) from exc
            except Exception:
                connection.rollback()
                raise
        finally:
            connection.close()

        return self._get_observation(normalized_id)

    def list_observations(
        self,
        workorder_id: str,
        *,
        limit: int = DEFAULT_OBSERVATION_PAGE_SIZE,
        offset: int = 0,
    ) -> ObservationPage:
        """List a workorder's observations chronologically."""

        public_id = normalize_workorder_id(workorder_id)
        limit = page_limit(limit, MAX_OBSERVATION_PAGE_SIZE)
        offset = page_offset(offset)

        connection = self._database.connect()
        try:
            target_internal_id = _require_workorder(
                connection,
                public_id,
                role="Workorder",
            )
            total = int(
                connection.execute(
                    "SELECT COUNT(*) FROM observations WHERE workorder_id = ?",
                    (target_internal_id,),
                ).fetchone()[0]
            )
            rows = connection.execute(
                f"""
                {_OBSERVATION_SELECT}
                WHERE o.workorder_id = ?
                ORDER BY o.id ASC
                LIMIT ? OFFSET ?
                """,
                (target_internal_id, limit, offset),
            ).fetchall()
        finally:
            connection.close()

        items = tuple(_row_to_observation(row) for row in rows)
        has_more = offset + len(items) < total
        next_offset = offset + len(items) if has_more else None
        return ObservationPage(
            items=items,
            total=total,
            offset=offset,
            has_more=has_more,
            next_offset=next_offset,
        )

    def _get_observation(self, observation_id: int) -> Observation:
        connection = self._database.connect()
        try:
            row = connection.execute(
                f"{_OBSERVATION_SELECT} WHERE o.id = ?",
                (observation_id,),
            ).fetchone()
        finally:
            connection.close()

        if row is None:
            raise NotFoundError(f"Observation '{observation_id}' was not found.")
        return _row_to_observation(row)


def _require_workorder(
    connection: sqlite3.Connection,
    public_id: str,
    *,
    role: str,
) -> int:
    row = connection.execute(
        "SELECT id FROM workorders WHERE public_id = ?",
        (public_id,),
    ).fetchone()
    if row is None:
        raise NotFoundError(f"{role} '{public_id}' was not found.")
    return int(row["id"])


def _validate_observation_id(observation_id: int) -> int:
    if (
        not isinstance(observation_id, int)
        or isinstance(observation_id, bool)
        or observation_id < 1
        or observation_id > SQLITE_MAX_INT
    ):
        raise ValidationError("observation_id must be a positive SQLite integer.")
    return observation_id


def _row_to_observation(row: sqlite3.Row) -> Observation:
    related = row["related_workorder_id"]
    return Observation(
        id=int(row["id"]),
        workorder_id=str(row["workorder_id"]),
        related_workorder_id=str(related) if related is not None else None,
        observation=str(row["observation"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )
