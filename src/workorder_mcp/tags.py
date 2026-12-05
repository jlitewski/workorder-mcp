"""Workorder tag normalization and storage helpers."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence

from workorder_mcp.errors import ValidationError

MAX_TAG_LENGTH = 50
MAX_TAGS_PER_WORKORDER = 20
TAG_SEPARATOR = "\x1f"


def normalize_tags(
    value: Sequence[str] | None,
    *,
    field: str,
) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise ValidationError(f"{field} must be a list of tags.")
    if len(value) > MAX_TAGS_PER_WORKORDER:
        raise ValidationError(f"{field} must contain at most {MAX_TAGS_PER_WORKORDER} tags.")
    normalized: set[str] = set()
    for tag in value:
        if not isinstance(tag, str):
            raise ValidationError(f"{field} must contain only strings.")
        normalized_tag = tag.strip().casefold()
        if not normalized_tag:
            raise ValidationError(f"{field} must not contain empty tags.")
        if any(ord(character) < 32 or ord(character) == 127 for character in normalized_tag):
            raise ValidationError(f"{field} must not contain control characters.")
        if len(normalized_tag) > MAX_TAG_LENGTH:
            raise ValidationError(f"{field} tags must be at most {MAX_TAG_LENGTH} characters.")
        normalized.add(normalized_tag)
    return tuple(sorted(normalized))


def parse_tags(value: str) -> tuple[str, ...]:
    if not value:
        return ()
    return tuple(sorted(value.split(TAG_SEPARATOR)))


def insert_tags(
    connection: sqlite3.Connection,
    *,
    workorder_id: int,
    tags: Sequence[str],
    created_at: str,
) -> None:
    for tag in tags:
        connection.execute(
            """
            INSERT INTO workorder_tags (workorder_id, tag, created_at)
            VALUES (?, ?, ?)
            """,
            (workorder_id, tag, created_at),
        )


def replace_tags(
    connection: sqlite3.Connection,
    *,
    workorder_id: int,
    tags: Sequence[str],
    created_at: str,
) -> None:
    connection.execute(
        "DELETE FROM workorder_tags WHERE workorder_id = ?",
        (workorder_id,),
    )
    insert_tags(
        connection,
        workorder_id=workorder_id,
        tags=tags,
        created_at=created_at,
    )


def current_tags(connection: sqlite3.Connection, workorder_id: int) -> tuple[str, ...]:
    rows = connection.execute(
        "SELECT tag FROM workorder_tags WHERE workorder_id = ? ORDER BY tag",
        (workorder_id,),
    ).fetchall()
    return tuple(str(row["tag"]) for row in rows)
