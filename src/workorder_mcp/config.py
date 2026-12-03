"""Project-root and database-path resolution."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

AGENTS_DIRECTORY = ".agents"
DATABASE_FILENAME = "workorders.sqlite"
DATABASE_PATH_ENV = "WORKORDER_DB_PATH"


@dataclass(frozen=True, slots=True)
class Settings:
    """Resolved project and database locations."""

    project_root: Path
    db_path: Path


def resolve_project_root(start: Path | None = None) -> Path:
    """Return the nearest project root at or above *start*.

    A directory is considered a project root when it contains a ``.git``
    entry (directory or worktree file) or an ``.agents/workorders.sqlite``
    database. The search stops before the user's home directory, so global
    agent configuration cannot capture unrelated projects. When no marker is
    found, the resolved start directory itself is returned.
    """

    candidate = (start or Path.cwd()).expanduser()
    if candidate.is_file():
        candidate = candidate.parent
    candidate = candidate.resolve()

    home = Path.home().resolve()
    started_at_home = candidate == home

    for directory in (candidate, *candidate.parents):
        if directory == home and not started_at_home:
            break
        if (directory / ".git").exists():
            return directory
        if (directory / AGENTS_DIRECTORY / DATABASE_FILENAME).is_file():
            return directory

    return candidate


def load_settings(
    *,
    start: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Settings:
    """Resolve settings for the current project.

    ``WORKORDER_DB_PATH`` takes precedence over automatic project discovery.
    Relative override paths are resolved against *start* (or the process
    working directory when *start* is omitted).
    """

    cwd = (start or Path.cwd()).expanduser()
    if cwd.is_file():
        cwd = cwd.parent
    cwd = cwd.resolve()

    project_root = resolve_project_root(cwd)
    environment = os.environ if env is None else env
    override = environment.get(DATABASE_PATH_ENV, "").strip()

    if override:
        db_path = Path(override).expanduser()
        if not db_path.is_absolute():
            db_path = cwd / db_path
        db_path = db_path.resolve()
    else:
        db_path = (project_root / AGENTS_DIRECTORY / DATABASE_FILENAME).resolve()

    return Settings(project_root=project_root, db_path=db_path)
