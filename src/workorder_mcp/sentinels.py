"""Shared sentinel values for optional update arguments."""

from __future__ import annotations


class UnsetType:
    """Marker type for an argument that was not provided."""

    __slots__ = ()


UNSET = UnsetType()
