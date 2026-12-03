"""Workorder public identifier parsing."""

from __future__ import annotations

import re

from workorder_mcp.errors import ValidationError

MAX_WORKORDER_ID_LENGTH = 64
_WORKORDER_ID_PATTERN = re.compile(r"^[A-Z]+-[1-9]\d*$")


def normalize_workorder_id(value: str) -> str:
    """Validate and canonicalize a workorder public ID."""

    if not isinstance(value, str):
        raise ValidationError("workorder_id must be a string.")
    normalized = value.strip().upper()
    if len(normalized) > MAX_WORKORDER_ID_LENGTH or not _WORKORDER_ID_PATTERN.fullmatch(normalized):
        display = normalized[:80] + ("..." if len(normalized) > 80 else "")
        raise ValidationError(f"Invalid workorder ID '{display}'. Expected a value such as 'A-1'.")
    return normalized
