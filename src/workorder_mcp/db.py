"""SQLite schema and connection management."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from workorder_mcp.config import AGENTS_DIRECTORY
from workorder_mcp.errors import DatabaseError, SchemaVersionError

SCHEMA_VERSION = 1

REQUIRED_TABLES = frozenset(
    {
        "groups",
        "workorders",
        "workorder_history",
        "observations",
    }
)

REQUIRED_TRIGGERS = frozenset(
    {
        "workorder_history_no_update",
        "workorder_history_no_delete",
        "observations_no_delete",
    }
)

SCHEMA_STATEMENTS = (
    """
    CREATE TABLE groups (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL CHECK (length(trim(name)) > 0),
        name_key TEXT NOT NULL UNIQUE CHECK (length(trim(name_key)) > 0),
        shorthand TEXT NOT NULL UNIQUE CHECK (shorthand = upper(shorthand)),
        shorthand_index INTEGER NOT NULL UNIQUE CHECK (shorthand_index > 0),
        brief TEXT NOT NULL CHECK (length(trim(brief)) > 0),
        description TEXT NOT NULL DEFAULT '',
        next_workorder_number INTEGER NOT NULL DEFAULT 1
            CHECK (next_workorder_number > 0),
        created_at TEXT NOT NULL
    ) STRICT
    """,
    """
    CREATE TABLE workorders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        public_id TEXT NOT NULL UNIQUE,
        group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE RESTRICT,
        number INTEGER NOT NULL CHECK (number > 0),
        title TEXT NOT NULL CHECK (length(trim(title)) > 0),
        brief TEXT NOT NULL CHECK (length(trim(brief)) > 0),
        description TEXT NOT NULL DEFAULT '',
        kind TEXT NOT NULL CHECK (kind IN ('feature', 'bug', 'task', 'chore')),
        status TEXT NOT NULL CHECK (
            status IN ('open', 'in_progress', 'blocked', 'done', 'cancelled')
        ),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE (group_id, number)
    ) STRICT
    """,
    """
    CREATE TABLE workorder_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        workorder_id INTEGER NOT NULL REFERENCES workorders(id) ON DELETE CASCADE,
        sequence INTEGER NOT NULL CHECK (sequence > 0),
        action TEXT NOT NULL CHECK (
            action IN ('created', 'updated', 'observation_added', 'observation_updated')
        ),
        changes_json TEXT NOT NULL CHECK (json_valid(changes_json)),
        created_at TEXT NOT NULL,
        UNIQUE (workorder_id, sequence)
    ) STRICT
    """,
    """
    CREATE TABLE observations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        workorder_id INTEGER NOT NULL REFERENCES workorders(id) ON DELETE CASCADE,
        related_workorder_id INTEGER REFERENCES workorders(id) ON DELETE SET NULL,
        observation TEXT NOT NULL CHECK (length(trim(observation)) > 0),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        CHECK (related_workorder_id IS NULL OR related_workorder_id <> workorder_id)
    ) STRICT
    """,
    """
    CREATE INDEX idx_workorders_group_number
    ON workorders(group_id, number)
    """,
    """
    CREATE INDEX idx_workorders_status_updated
    ON workorders(status, updated_at DESC, id DESC)
    """,
    """
    CREATE INDEX idx_workorders_kind_updated
    ON workorders(kind, updated_at DESC, id DESC)
    """,
    """
    CREATE INDEX idx_workorders_updated
    ON workorders(updated_at DESC, id DESC)
    """,
    """
    CREATE INDEX idx_observations_workorder
    ON observations(workorder_id, id)
    """,
    """
    CREATE INDEX idx_history_workorder_sequence
    ON workorder_history(workorder_id, sequence DESC)
    """,
    """
    CREATE TRIGGER workorder_history_no_update
    BEFORE UPDATE ON workorder_history
    BEGIN
        SELECT RAISE(ABORT, 'workorder_history is append-only');
    END
    """,
    """
    CREATE TRIGGER workorder_history_no_delete
    BEFORE DELETE ON workorder_history
    BEGIN
        SELECT RAISE(ABORT, 'workorder_history is append-only');
    END
    """,
    """
    CREATE TRIGGER observations_no_delete
    BEFORE DELETE ON observations
    BEGIN
        SELECT RAISE(ABORT, 'observations cannot be deleted');
    END
    """,
)


class Database:
    """A project-local SQLite database."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path).expanduser().resolve()

    def connect(self) -> sqlite3.Connection:
        """Open a configured connection, creating the parent directory."""

        connection: sqlite3.Connection | None = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(
                self.path,
                timeout=5.0,
                isolation_level=None,
            )
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("PRAGMA synchronous = NORMAL")
            connection.execute("PRAGMA busy_timeout = 5000")
        except (OSError, sqlite3.Error) as exc:
            if connection is not None:
                connection.close()
            raise DatabaseError(f"Could not open database at {self.path}: {exc}") from exc
        return connection

    def initialize(self) -> None:
        """Create or validate the database schema."""

        connection = self.connect()
        try:
            version = _read_schema_version(connection)
            if version > SCHEMA_VERSION:
                raise SchemaVersionError(
                    f"Database at {self.path} uses schema version {version}, "
                    f"but this server supports at most {SCHEMA_VERSION}. "
                    "Upgrade the workorder server or use a separate database."
                )

            if version == 0:
                _create_schema(connection)
                version = _read_schema_version(connection)

            if version != SCHEMA_VERSION:
                raise SchemaVersionError(
                    f"Database at {self.path} has schema version {version}; "
                    f"expected {SCHEMA_VERSION}."
                )

            _verify_schema(connection)
        except sqlite3.DatabaseError as exc:
            raise DatabaseError(f"Could not initialize database at {self.path}: {exc}") from exc
        finally:
            connection.close()


def _read_schema_version(connection: sqlite3.Connection) -> int:
    row = connection.execute("PRAGMA user_version").fetchone()
    return int(row[0])


def _create_schema(connection: sqlite3.Connection) -> None:
    connection.execute("BEGIN IMMEDIATE")
    try:
        # Another process may have initialized the database while this
        # connection was waiting for the write lock.
        if _read_schema_version(connection) != 0:
            connection.rollback()
            return

        existing = {
            row["name"]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        if existing:
            raise DatabaseError(
                f"Database at {connection.execute('PRAGMA database_list').fetchone()['file']} "
                "contains unversioned workorder tables. Back it up and remove it before retrying."
            )

        for statement in SCHEMA_STATEMENTS:
            connection.execute(statement)
        connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        connection.commit()
    except Exception:
        connection.rollback()
        raise


def _verify_schema(connection: sqlite3.Connection) -> None:
    tables = {
        row["name"]
        for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    missing_tables = REQUIRED_TABLES - tables
    if missing_tables:
        missing = ", ".join(sorted(missing_tables))
        raise SchemaVersionError(
            f"Database at {connection.execute('PRAGMA database_list').fetchone()['file']} "
            f"is missing required tables: {missing}."
        )

    triggers = {
        row["name"]
        for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")
    }
    missing_triggers = REQUIRED_TRIGGERS - triggers
    if missing_triggers:
        missing = ", ".join(sorted(missing_triggers))
        raise SchemaVersionError(
            f"Database at {connection.execute('PRAGMA database_list').fetchone()['file']} "
            f"is missing required triggers: {missing}."
        )


def default_database_path(project_root: Path) -> Path:
    """Return the canonical database path for a project."""

    return (project_root / AGENTS_DIRECTORY / "workorders.sqlite").resolve()
