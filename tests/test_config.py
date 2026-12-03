from __future__ import annotations

from pathlib import Path

import pytest

from workorder_mcp.config import (
    DATABASE_FILENAME,
    DATABASE_PATH_ENV,
    load_settings,
    resolve_project_root,
)


def test_resolves_project_root_from_git_directory(tmp_path: Path) -> None:
    project = tmp_path / "project"
    nested = project / "src" / "nested"
    nested.mkdir(parents=True)
    (project / ".git").mkdir()

    assert resolve_project_root(nested) == project


def test_resolves_project_root_from_git_worktree_file(tmp_path: Path) -> None:
    project = tmp_path / "project"
    nested = project / "src"
    nested.mkdir(parents=True)
    (project / ".git").write_text("gitdir: /tmp/example\n", encoding="utf-8")

    assert resolve_project_root(nested) == project


def test_resolves_project_root_from_agents_database(tmp_path: Path) -> None:
    project = tmp_path / "project"
    nested = project / "src"
    nested.mkdir(parents=True)
    (project / ".agents").mkdir()
    (project / ".agents" / DATABASE_FILENAME).write_text("", encoding="utf-8")

    assert resolve_project_root(nested) == project


def test_agents_directory_without_database_is_not_a_project_marker(
    tmp_path: Path,
) -> None:
    global_agents = tmp_path / "home" / ".agents"
    global_agents.mkdir(parents=True)
    project = tmp_path / "home" / "code" / "project"
    project.mkdir(parents=True)

    assert resolve_project_root(project) == project


def test_home_markers_do_not_capture_nested_projects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / ".git").mkdir()
    (home / ".agents").mkdir()
    (home / ".agents" / DATABASE_FILENAME).write_text("", encoding="utf-8")
    project = home / "code" / "project"
    project.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))

    assert resolve_project_root(project) == project


def test_home_can_be_project_root_when_starting_there(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / ".git").mkdir()
    monkeypatch.setenv("HOME", str(home))

    assert resolve_project_root(home) == home


def test_nearest_project_marker_wins(tmp_path: Path) -> None:
    outer = tmp_path / "outer"
    inner = outer / "packages" / "inner"
    nested = inner / "src"
    nested.mkdir(parents=True)
    (outer / ".git").mkdir()
    (inner / ".agents").mkdir()
    (inner / ".agents" / DATABASE_FILENAME).write_text("", encoding="utf-8")

    assert resolve_project_root(nested) == inner


def test_falls_back_to_start_directory(tmp_path: Path) -> None:
    start = tmp_path / "standalone"
    start.mkdir()

    assert resolve_project_root(start) == start


def test_accepts_a_file_start_path(tmp_path: Path) -> None:
    project = tmp_path / "project"
    nested = project / "src"
    nested.mkdir(parents=True)
    (project / ".git").mkdir()
    source_file = nested / "module.py"
    source_file.write_text("", encoding="utf-8")

    assert resolve_project_root(source_file) == project


def test_default_database_is_project_local(tmp_path: Path) -> None:
    project = tmp_path / "project"
    nested = project / "src"
    nested.mkdir(parents=True)
    (project / ".git").mkdir()

    settings = load_settings(start=nested, env={})

    assert settings.project_root == project
    assert settings.db_path == project / ".agents" / DATABASE_FILENAME


def test_relative_database_override_is_resolved_against_start(tmp_path: Path) -> None:
    project = tmp_path / "project"
    nested = project / "src"
    nested.mkdir(parents=True)
    (project / ".git").mkdir()

    settings = load_settings(
        start=nested,
        env={DATABASE_PATH_ENV: "../custom/workorders.sqlite"},
    )

    assert settings.db_path == (nested / "../custom/workorders.sqlite").resolve()


def test_absolute_database_override_is_preserved(tmp_path: Path) -> None:
    project = tmp_path / "project"
    nested = project / "src"
    nested.mkdir(parents=True)
    (project / ".git").mkdir()
    override = tmp_path / "elsewhere" / "workorders.sqlite"

    settings = load_settings(start=nested, env={DATABASE_PATH_ENV: str(override)})

    assert settings.db_path == override


def test_empty_database_override_is_ignored(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / ".git").mkdir()

    settings = load_settings(start=project, env={DATABASE_PATH_ENV: "   "})

    assert settings.db_path == project / ".agents" / DATABASE_FILENAME


def test_tilde_database_override_expands_home(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    project = tmp_path / "project"
    project.mkdir()

    settings = load_settings(
        start=project,
        env={DATABASE_PATH_ENV: "~/workorders.sqlite"},
    )

    assert settings.db_path == home / "workorders.sqlite"


def test_projects_resolve_to_independent_databases(tmp_path: Path) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    (first / ".git").mkdir()
    (second / ".git").mkdir()

    first_settings = load_settings(start=first, env={})
    second_settings = load_settings(start=second, env={})

    assert first_settings.db_path != second_settings.db_path
