"""Bijective base-26 shorthand encoding."""

from __future__ import annotations

import re

_SHORTHAND_PATTERN = re.compile(r"^[A-Z]+$")


def index_to_shorthand(index: int) -> str:
    """Convert a 1-based index to A, B, ..., Z, AA, AB, ..."""

    if not isinstance(index, int) or isinstance(index, bool) or index < 1:
        raise ValueError("Shorthand index must be a positive integer")

    characters: list[str] = []
    remaining = index
    while remaining:
        remaining, remainder = divmod(remaining - 1, 26)
        characters.append(chr(ord("A") + remainder))

    return "".join(reversed(characters))


def shorthand_to_index(shorthand: str) -> int:
    """Convert a shorthand to its 1-based index."""

    normalized = shorthand.strip().upper()
    if not normalized or not _SHORTHAND_PATTERN.fullmatch(normalized):
        raise ValueError(f"Invalid shorthand: {shorthand!r}")

    index = 0
    for character in normalized:
        index = index * 26 + (ord(character) - ord("A") + 1)
    return index


def is_shorthand(value: str) -> bool:
    """Return whether *value* is a valid shorthand."""

    normalized = value.strip().upper()
    return bool(normalized and _SHORTHAND_PATTERN.fullmatch(normalized))
