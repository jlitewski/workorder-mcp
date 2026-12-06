"""SQLite schema and connection management."""

from __future__ import annotations

import contextlib
import sqlite3
from pathlib import Path

from workorder_mcp.config import AGENTS_DIRECTORY
from workorder_mcp.errors import DatabaseError, SchemaVersionError

BASE_SCHEMA_VERSION = 1
SCHEMA_VERSION = 7

REQUIRED_TABLES = frozenset(
    {
        "groups",
        "workorders",
        "workorder_history",
        "observations",
        "workorder_links",
        "workorder_tags",
        "workorder_fts",
    }
)

REQUIRED_TRIGGERS = frozenset(
    {
        "workorder_history_no_update",
        "workorder_history_no_delete",
        "observations_no_delete",
        "workorders_fts_ai",
        "workorders_fts_ad",
        "workorders_fts_au",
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

# Each entry upgrades a database to the version in its key. Statements run in
# order inside one transaction, and the version is written only on success.
MIGRATIONS: dict[int, tuple[str, ...]] = {
    2: (
        """
        ALTER TABLE workorders
        ADD COLUMN priority INTEGER CHECK (priority IS NULL OR priority >= 0)
        """,
        """
        CREATE INDEX idx_workorders_priority
        ON workorders(priority ASC, id ASC)
        """,
    ),
    3: (
        """
        CREATE TABLE workorder_links (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            from_workorder_id INTEGER NOT NULL
                REFERENCES workorders(id) ON DELETE CASCADE,
            to_workorder_id INTEGER NOT NULL
                REFERENCES workorders(id) ON DELETE CASCADE,
            link_type TEXT NOT NULL CHECK (link_type IN ('blocks', 'relates')),
            created_at TEXT NOT NULL,
            UNIQUE (from_workorder_id, to_workorder_id, link_type),
            CHECK (from_workorder_id <> to_workorder_id)
        ) STRICT
        """,
        """
        CREATE INDEX idx_workorder_links_to
        ON workorder_links(to_workorder_id, link_type)
        """,
    ),
    4: (
        """
        ALTER TABLE workorders
        ADD COLUMN closed_at TEXT
        """,
        # Backfill legacy closed workorders from the last status transition so
        # closed-date filters work immediately after migration.
        """
        UPDATE workorders
        SET closed_at = (
            SELECT h.created_at
            FROM workorder_history h
            WHERE h.workorder_id = workorders.id
              AND h.action = 'updated'
              AND json_extract(h.changes_json, '$.status.to') IN ('done', 'cancelled')
            ORDER BY h.sequence DESC
            LIMIT 1
        )
        WHERE status IN ('done', 'cancelled') AND closed_at IS NULL
        """,
        """
        UPDATE workorders
        SET closed_at = updated_at
        WHERE status IN ('done', 'cancelled') AND closed_at IS NULL
        """,
        """
        CREATE INDEX idx_workorders_closed_at
        ON workorders(closed_at DESC)
        """,
    ),
    5: (
        """
        ALTER TABLE groups
        ADD COLUMN archived_at TEXT
        """,
        """
        ALTER TABLE workorders
        ADD COLUMN archived_at TEXT
        """,
        """
        CREATE INDEX idx_workorders_archived
        ON workorders(archived_at)
        """,
    ),
    6: (
        """
        CREATE TABLE workorder_tags (
            workorder_id INTEGER NOT NULL
                REFERENCES workorders(id) ON DELETE CASCADE,
            tag TEXT NOT NULL CHECK (length(trim(tag)) > 0),
            created_at TEXT NOT NULL,
            PRIMARY KEY (workorder_id, tag)
        ) STRICT
        """,
        """
        CREATE INDEX idx_workorder_tags_tag
        ON workorder_tags(tag, workorder_id)
        """,
    ),
    7: (
        """
        CREATE VIRTUAL TABLE workorder_fts USING fts5(
            title,
            brief,
            description,
            content='workorders',
            content_rowid='id',
            tokenize='trigram'
        )
        """,
        """
        CREATE TRIGGER workorders_fts_ai
        AFTER INSERT ON workorders
        BEGIN
            INSERT INTO workorder_fts(rowid, title, brief, description)
            VALUES (new.id, new.title, new.brief, new.description);
        END
        """,
        """
        CREATE TRIGGER workorders_fts_ad
        AFTER DELETE ON workorders
        BEGIN
            INSERT INTO workorder_fts(workorder_fts, rowid, title, brief, description)
            VALUES ('delete', old.id, old.title, old.brief, old.description);
        END
        """,
        """
        CREATE TRIGGER workorders_fts_au
        AFTER UPDATE OF title, brief, description ON workorders
        BEGIN
            INSERT INTO workorder_fts(workorder_fts, rowid, title, brief, description)
            VALUES ('delete', old.id, old.title, old.brief, old.description);
            INSERT INTO workorder_fts(rowid, title, brief, description)
            VALUES (new.id, new.title, new.brief, new.description);
        END
        """,
        """
        INSERT INTO workorder_fts(workorder_fts) VALUES('rebuild')
        """,
    ),
}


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

        _require_fts5()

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

            while version < SCHEMA_VERSION:
                _apply_migration(connection, version + 1)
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

        _ensure_agents_gitignore(self.path.parent)


def _require_fts5() -> None:
    """Fail fast when SQLite lacks FTS5 or its trigram tokenizer.

    Ranked search needs contiguous-substring matching, which the trigram
    tokenizer provides. Probe a throwaway in-memory database so a corrupt or
    unreadable project database cannot masquerade as a missing FTS5 module.
    """

    probe: sqlite3.Connection | None = None
    try:
        probe = sqlite3.connect(":memory:")
        probe.execute("CREATE VIRTUAL TABLE fts_probe USING fts5(value, tokenize='trigram')")
    except sqlite3.Error as exc:
        raise DatabaseError(
            "This SQLite build lacks FTS5 with the trigram tokenizer, which "
            "workorder-mcp requires for ranked search. Install a Python/SQLite "
            f"build with FTS5 enabled. ({exc})"
        ) from exc
    finally:
        if probe is not None:
            probe.close()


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
        connection.execute(f"PRAGMA user_version = {BASE_SCHEMA_VERSION}")
        connection.commit()
    except Exception:
        connection.rollback()
        raise


def _apply_migration(connection: sqlite3.Connection, target: int) -> None:
    statements = MIGRATIONS.get(target)
    if statements is None:
        raise SchemaVersionError(f"No migration is defined for schema version {target}.")

    connection.execute("BEGIN IMMEDIATE")
    try:
        current = _read_schema_version(connection)
        if current >= target:
            # Another process completed this migration while we waited.
            connection.rollback()
            return
        if current != target - 1:
            raise SchemaVersionError(
                f"Database at {connection.execute('PRAGMA database_list').fetchone()['file']} "
                f"has schema version {current}; cannot migrate directly to {target}."
            )

        for statement in statements:
            connection.execute(statement)
        connection.execute(f"PRAGMA user_version = {target}")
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


def _ensure_agents_gitignore(directory: Path) -> None:
    """Ignore local state in a project's .agents directory.

    Only directories named ``.agents`` are touched, and an existing file is
    never overwritten. Failure to write is not fatal to the database.
    """

    if directory.name != AGENTS_DIRECTORY:
        return
    gitignore = directory / ".gitignore"
    if gitignore.exists():
        return
    with contextlib.suppress(OSError):
        gitignore.write_text("*\n", encoding="utf-8")


def default_database_path(project_root: Path) -> Path:
    """Return the canonical database path for a project."""

    return (project_root / AGENTS_DIRECTORY / "workorders.sqlite").resolve()
