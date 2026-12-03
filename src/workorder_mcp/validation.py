"""Shared input validation helpers."""

from __future__ import annotations

from workorder_mcp.errors import ValidationError

SQLITE_MAX_INT = 9_223_372_036_854_775_807


def required_text(field: str, value: str, max_length: int) -> str:
    """Validate and normalize required text."""

    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a string.")
    normalized = value.strip()
    if not normalized:
        raise ValidationError(f"{field} must not be empty.")
    if "\x00" in normalized:
        raise ValidationError(f"{field} must not contain NUL characters.")
    if len(normalized) > max_length:
        raise ValidationError(f"{field} must be at most {max_length} characters.")
    return normalized


def optional_text(field: str, value: str | None, max_length: int) -> str:
    """Validate and normalize optional text, returning an empty string for null."""

    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a string or null.")
    normalized = value.strip()
    if "\x00" in normalized:
        raise ValidationError(f"{field} must not contain NUL characters.")
    if len(normalized) > max_length:
        raise ValidationError(f"{field} must be at most {max_length} characters.")
    return normalized


def page_limit(limit: int, maximum: int) -> int:
    """Validate a page-size limit."""

    if not isinstance(limit, int) or isinstance(limit, bool):
        raise ValidationError("limit must be an integer.")
    if limit < 1 or limit > maximum:
        raise ValidationError(f"limit must be between 1 and {maximum}.")
    return limit


def page_offset(offset: int) -> int:
    """Validate a page offset."""

    if not isinstance(offset, int) or isinstance(offset, bool):
        raise ValidationError("offset must be an integer.")
    if offset < 0:
        raise ValidationError("offset must be zero or greater.")
    if offset > SQLITE_MAX_INT:
        raise ValidationError("offset is too large.")
    return offset
