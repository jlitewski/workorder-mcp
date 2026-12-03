"""Domain errors raised by the workorder service."""

from __future__ import annotations


class WorkorderError(Exception):
    """Base class for expected workorder errors."""


class DatabaseError(WorkorderError):
    """The workorder database could not be opened or initialized."""


class SchemaVersionError(DatabaseError):
    """The database schema is newer or otherwise incompatible."""


class ValidationError(WorkorderError):
    """Input failed domain validation."""


class ConflictError(WorkorderError):
    """An operation conflicts with existing data."""


class NotFoundError(WorkorderError):
    """A requested resource does not exist."""
