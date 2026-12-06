from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from workorder_mcp.db import (
    BASE_SCHEMA_VERSION,
    REQUIRED_TABLES,
    REQUIRED_TRIGGERS,
    SCHEMA_STATEMENTS,
    SCHEMA_VERSION,
    Database,
    default_database_path,
)
from workorder_mcp.errors import DatabaseError, SchemaVersionError


def make_database(tmp_path: Path) -> Database:
    database = Database(tmp_path / "project" / ".agents" / "workorders.sqlite")
    database.initialize()
    return database


def insert_group(connection: sqlite3.Connection, name: str = "Backend") -> int:
    connection.execute(
        """
        INSERT INTO groups (
            name, name_key, shorthand, shorthand_index, brief, created_at
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        (name, name.casefold(), "A", 1, "Backend work", "2026-12-02T00:00:00Z"),
    )
    row = connection.execute("SELECT last_insert_rowid()").fetchone()
    assert row is not None
    return int(row[0])


def insert_workorder(
    connection: sqlite3.Connection,
    group_id: int,
    *,
    number: int = 1,
    public_id: str = "A-1",
) -> int:
    connection.execute(
        """
        INSERT INTO workorders (
            public_id, group_id, number, title, brief, kind, status,
            created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            public_id,
            group_id,
            number,
            "Fix login",
            "Login fails",
            "bug",
            "open",
            "2026-12-02T00:00:00Z",
            "2026-12-02T00:00:00Z",
        ),
    )
    row = connection.execute("SELECT last_insert_rowid()").fetchone()
    assert row is not None
    return int(row[0])


def test_initialize_creates_database_and_parent_directory(tmp_path: Path) -> None:
    database = make_database(tmp_path)

    assert database.path.exists()
    assert database.path.parent.name == ".agents"


def test_initialize_sets_schema_version_and_objects(tmp_path: Path) -> None:
    database = make_database(tmp_path)
    connection = database.connect()
    try:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        tables = {
            row["name"]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        triggers = {
            row["name"]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")
        }
    finally:
        connection.close()

    assert version == SCHEMA_VERSION
    assert tables >= REQUIRED_TABLES
    assert triggers >= REQUIRED_TRIGGERS


def test_initialize_ignores_the_agents_directory_in_git(tmp_path: Path) -> None:
    database = make_database(tmp_path)

    gitignore = database.path.parent / ".gitignore"

    assert gitignore.read_text(encoding="utf-8") == "*\n"


def test_initialize_preserves_existing_agents_gitignore(tmp_path: Path) -> None:
    agents = tmp_path / "project" / ".agents"
    agents.mkdir(parents=True)
    gitignore = agents / ".gitignore"
    gitignore.write_text("!keep-me\n", encoding="utf-8")

    database = Database(agents / "workorders.sqlite")
    database.initialize()

    assert gitignore.read_text(encoding="utf-8") == "!keep-me\n"


def test_initialize_does_not_add_gitignore_outside_agents(tmp_path: Path) -> None:
    directory = tmp_path / "custom"
    database = Database(directory / "workorders.sqlite")

    database.initialize()

    assert not (directory / ".gitignore").exists()


def test_initialize_is_idempotent(tmp_path: Path) -> None:
    database = make_database(tmp_path)
    database.initialize()
    database.initialize()

    connection = database.connect()
    try:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    finally:
        connection.close()


def test_newer_schema_version_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "future.sqlite"
    connection = sqlite3.connect(path)
    connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    connection.close()

    database = Database(path)
    with pytest.raises(SchemaVersionError, match="uses schema version"):
        database.initialize()


def test_base_schema_database_is_migrated_without_losing_data(tmp_path: Path) -> None:
    path = tmp_path / "legacy.sqlite"
    connection = sqlite3.connect(path)
    try:
        for statement in SCHEMA_STATEMENTS:
            connection.execute(statement)
        connection.execute(f"PRAGMA user_version = {BASE_SCHEMA_VERSION}")
        group_id = insert_group(connection)
        insert_workorder(connection, group_id)
        connection.commit()
    finally:
        connection.close()

    database = Database(path)
    database.initialize()

    connection = database.connect()
    try:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(workorders)")}
        workorder = connection.execute("SELECT public_id, priority FROM workorders").fetchone()
        tables = {
            row["name"]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
    finally:
        connection.close()

    assert version == SCHEMA_VERSION
    assert "priority" in columns
    assert "workorder_links" in tables
    assert "workorder_tags" in tables
    assert workorder["public_id"] == "A-1"
    assert workorder["priority"] is None


def test_migration_backfills_closed_at_from_history(tmp_path: Path) -> None:
    path = tmp_path / "legacy.sqlite"
    connection = sqlite3.connect(path)
    try:
        for statement in SCHEMA_STATEMENTS:
            connection.execute(statement)
        connection.execute(f"PRAGMA user_version = {BASE_SCHEMA_VERSION}")
        group_id = insert_group(connection)
        workorder_id = insert_workorder(connection, group_id)
        connection.execute(
            "UPDATE workorders SET status = 'done', "
            "updated_at = '2026-12-02T13:00:00Z' WHERE id = ?",
            (workorder_id,),
        )
        connection.execute(
            """
            INSERT INTO workorder_history (
                workorder_id, sequence, action, changes_json, created_at
            ) VALUES (?, 1, 'updated', ?, '2026-12-02T12:30:00Z')
            """,
            (workorder_id, '{"status":{"from":"open","to":"done"}}'),
        )
        connection.commit()
    finally:
        connection.close()

    Database(path).initialize()

    connection = sqlite3.connect(path)
    try:
        closed_at = connection.execute(
            "SELECT closed_at FROM workorders WHERE id = ?",
            (workorder_id,),
        ).fetchone()[0]
    finally:
        connection.close()

    assert closed_at == "2026-12-02T12:30:00Z"


def test_migration_backfills_closed_at_from_updated_at_without_history(
    tmp_path: Path,
) -> None:
    path = tmp_path / "legacy.sqlite"
    connection = sqlite3.connect(path)
    try:
        for statement in SCHEMA_STATEMENTS:
            connection.execute(statement)
        connection.execute(f"PRAGMA user_version = {BASE_SCHEMA_VERSION}")
        group_id = insert_group(connection)
        workorder_id = insert_workorder(connection, group_id)
        connection.execute(
            "UPDATE workorders SET status = 'cancelled', "
            "updated_at = '2026-12-02T13:00:00Z' WHERE id = ?",
            (workorder_id,),
        )
        connection.commit()
    finally:
        connection.close()

    Database(path).initialize()

    connection = sqlite3.connect(path)
    try:
        closed_at = connection.execute(
            "SELECT closed_at FROM workorders WHERE id = ?",
            (workorder_id,),
        ).fetchone()[0]
    finally:
        connection.close()

    assert closed_at == "2026-12-02T13:00:00Z"


def test_migrated_database_is_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "legacy.sqlite"
    connection = sqlite3.connect(path)
    try:
        for statement in SCHEMA_STATEMENTS:
            connection.execute(statement)
        connection.execute(f"PRAGMA user_version = {BASE_SCHEMA_VERSION}")
        connection.commit()
    finally:
        connection.close()

    database = Database(path)
    database.initialize()
    database.initialize()

    connection = database.connect()
    try:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    finally:
        connection.close()


def fts_match_count(connection: sqlite3.Connection, phrase: str) -> int:
    row = connection.execute(
        "SELECT COUNT(*) FROM workorder_fts WHERE workorder_fts MATCH ?",
        (phrase,),
    ).fetchone()
    assert row is not None
    return int(row[0])


def test_migration_builds_fts_index_for_existing_rows(tmp_path: Path) -> None:
    path = tmp_path / "legacy.sqlite"
    connection = sqlite3.connect(path)
    try:
        for statement in SCHEMA_STATEMENTS:
            connection.execute(statement)
        connection.execute(f"PRAGMA user_version = {BASE_SCHEMA_VERSION}")
        group_id = insert_group(connection)
        insert_workorder(connection, group_id)
        connection.commit()
    finally:
        connection.close()

    Database(path).initialize()

    connection = sqlite3.connect(path)
    try:
        matches = connection.execute(
            "SELECT rowid FROM workorder_fts WHERE workorder_fts MATCH 'login'"
        ).fetchall()
    finally:
        connection.close()

    assert len(matches) == 1


def test_fts_index_tracks_inserts_updates_and_deletes(tmp_path: Path) -> None:
    database = make_database(tmp_path)
    connection = database.connect()
    try:
        group_id = insert_group(connection)
        workorder_id = insert_workorder(connection, group_id)
        assert fts_match_count(connection, "fix") == 1

        connection.execute(
            "UPDATE workorders SET title = 'Renamed' WHERE id = ?",
            (workorder_id,),
        )
        assert fts_match_count(connection, "fix") == 0
        assert fts_match_count(connection, "renamed") == 1

        connection.execute(
            "UPDATE workorders SET description = 'new context' WHERE id = ?",
            (workorder_id,),
        )
        assert fts_match_count(connection, "new context") == 1

        connection.execute("DELETE FROM workorders WHERE id = ?", (workorder_id,))
        assert fts_match_count(connection, "renamed") == 0
        assert fts_match_count(connection, "new context") == 0
    finally:
        connection.close()


def test_missing_fts5_support_is_reported(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_connect = sqlite3.connect

    def fake_connect(database: str, *args: object, **kwargs: object) -> sqlite3.Connection:
        if database == ":memory:":
            raise sqlite3.OperationalError("no such module: fts5")
        return real_connect(database, *args, **kwargs)

    monkeypatch.setattr("workorder_mcp.db.sqlite3.connect", fake_connect)

    with pytest.raises(DatabaseError, match="FTS5"):
        Database(tmp_path / "workorders.sqlite").initialize()


def test_priority_check_constraint_is_enforced(tmp_path: Path) -> None:
    database = make_database(tmp_path)
    connection = database.connect()
    try:
        group_id = insert_group(connection)
        workorder_id = insert_workorder(connection, group_id)
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "UPDATE workorders SET priority = -1 WHERE id = ?",
                (workorder_id,),
            )
    finally:
        connection.close()


def test_unversioned_tables_are_rejected(tmp_path: Path) -> None:
    path = tmp_path / "partial.sqlite"
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)")
    connection.close()

    database = Database(path)
    with pytest.raises(DatabaseError, match="unversioned workorder tables"):
        database.initialize()


def test_corrupt_database_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "corrupt.sqlite"
    path.write_bytes(b"not a sqlite database")

    database = Database(path)
    with pytest.raises(DatabaseError, match="Could not open database"):
        database.initialize()


def test_database_parent_as_file_is_rejected(tmp_path: Path) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")

    database = Database(blocker / "workorders.sqlite")
    with pytest.raises(DatabaseError, match="Could not open database"):
        database.initialize()


def test_missing_trigger_is_rejected(tmp_path: Path) -> None:
    database = make_database(tmp_path)
    connection = database.connect()
    try:
        connection.execute("DROP TRIGGER workorder_history_no_update")
    finally:
        connection.close()

    with pytest.raises(SchemaVersionError, match="missing required triggers"):
        database.initialize()


def test_connections_enable_foreign_keys_and_wal(tmp_path: Path) -> None:
    database = make_database(tmp_path)
    connection = database.connect()
    try:
        foreign_keys = connection.execute("PRAGMA foreign_keys").fetchone()[0]
        journal_mode = connection.execute("PRAGMA journal_mode").fetchone()[0]
    finally:
        connection.close()

    assert foreign_keys == 1
    assert journal_mode.lower() == "wal"


def test_foreign_key_constraints_are_enforced(tmp_path: Path) -> None:
    database = make_database(tmp_path)
    connection = database.connect()
    try:
        with pytest.raises(sqlite3.IntegrityError):
            insert_workorder(connection, group_id=999)
    finally:
        connection.close()


def test_workorder_numbers_are_unique_within_a_group(tmp_path: Path) -> None:
    database = make_database(tmp_path)
    connection = database.connect()
    try:
        group_id = insert_group(connection)
        insert_workorder(connection, group_id, number=1)
        with pytest.raises(sqlite3.IntegrityError):
            insert_workorder(connection, group_id, number=1, public_id="A-2")
    finally:
        connection.close()


def test_history_is_append_only(tmp_path: Path) -> None:
    database = make_database(tmp_path)
    connection = database.connect()
    try:
        group_id = insert_group(connection)
        workorder_id = insert_workorder(connection, group_id)
        connection.execute(
            """
            INSERT INTO workorder_history (
                workorder_id, sequence, action, changes_json, created_at
            ) VALUES (?, 1, 'created', '{}', '2026-12-02T00:00:00Z')
            """,
            (workorder_id,),
        )

        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute('UPDATE workorder_history SET changes_json = \'{"status": "done"}\'')
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute("DELETE FROM workorder_history")
    finally:
        connection.close()


def test_observations_cannot_be_deleted(tmp_path: Path) -> None:
    database = make_database(tmp_path)
    connection = database.connect()
    try:
        group_id = insert_group(connection)
        workorder_id = insert_workorder(connection, group_id)
        connection.execute(
            """
            INSERT INTO observations (
                workorder_id, observation, created_at, updated_at
            ) VALUES (?, ?, ?, ?)
            """,
            (
                workorder_id,
                "Reuse the parser helper.",
                "2026-12-02T00:00:00Z",
                "2026-12-02T00:00:00Z",
            ),
        )

        with pytest.raises(sqlite3.IntegrityError, match="cannot be deleted"):
            connection.execute("DELETE FROM observations")
    finally:
        connection.close()


def test_observation_cannot_reference_itself(tmp_path: Path) -> None:
    database = make_database(tmp_path)
    connection = database.connect()
    try:
        group_id = insert_group(connection)
        workorder_id = insert_workorder(connection, group_id)
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                """
                INSERT INTO observations (
                    workorder_id, related_workorder_id, observation,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    workorder_id,
                    workorder_id,
                    "Self reference",
                    "2026-12-02T00:00:00Z",
                    "2026-12-02T00:00:00Z",
                ),
            )
    finally:
        connection.close()


def test_history_requires_valid_json(tmp_path: Path) -> None:
    database = make_database(tmp_path)
    connection = database.connect()
    try:
        group_id = insert_group(connection)
        workorder_id = insert_workorder(connection, group_id)
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                """
                INSERT INTO workorder_history (
                    workorder_id, sequence, action, changes_json, created_at
                ) VALUES (?, 1, 'created', 'not json', '2026-12-02T00:00:00Z')
                """,
                (workorder_id,),
            )
    finally:
        connection.close()


def test_default_database_path_is_project_local(tmp_path: Path) -> None:
    project = tmp_path / "project"

    assert default_database_path(project) == project / ".agents" / "workorders.sqlite"


def test_sqlite_backup_preserves_schema_and_data(tmp_path: Path) -> None:
    database = make_database(tmp_path)
    source = database.connect()
    try:
        group_id = insert_group(source)
        insert_workorder(source, group_id)
        backup_path = tmp_path / "backup.sqlite"
        backup = sqlite3.connect(backup_path)
        try:
            source.backup(backup)
        finally:
            backup.close()
    finally:
        source.close()

    backup = sqlite3.connect(backup_path)
    try:
        assert backup.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert backup.execute("SELECT COUNT(*) FROM groups").fetchone()[0] == 1
        assert backup.execute("SELECT COUNT(*) FROM workorders").fetchone()[0] == 1
        assert backup.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        backup.close()
