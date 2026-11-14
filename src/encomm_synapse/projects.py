"""Project registry for the SYNAPSE hub."""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from encomm_synapse.paths import target_id

PROJECTS_FILE = "projects.json"


class Project(BaseModel):
    """One registered target repository."""

    model_config = ConfigDict(frozen=True)

    id: str
    name: str
    path: str
    added_at: str


class ProjectRegistry:
    """Reads and writes ``config_dir / projects.json`` atomically."""

    def __init__(self, config_dir: Path) -> None:
        self.config_dir = config_dir
        self.file = config_dir / PROJECTS_FILE

    def list(self) -> list[Project]:
        """Return every registered project in insertion order."""
        if not self.file.is_file():
            return []
        try:
            raw = json.loads(self.file.read_text("utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"cannot read project registry {self.file}: {exc}") from exc
        if not isinstance(raw, dict) or not isinstance(raw.get("projects"), list):
            raise ValueError(
                f'cannot read project registry {self.file}: expected {{"projects": [...]}}'
            )
        try:
            return [Project.model_validate(item) for item in raw["projects"]]
        except ValueError as exc:
            raise ValueError(f"cannot read project registry {self.file}: {exc}") from exc

    def get(self, project_id: str) -> Project | None:
        """Return the project with ``project_id``, or None."""
        for project in self.list():
            if project.id == project_id:
                return project
        return None

    def add(self, path: Path) -> Project:
        """Register ``path`` (already registered folders are returned unchanged)."""
        resolved = Path(path).expanduser().resolve()
        if not resolved.is_dir():
            raise ValueError(f"not a directory: {resolved}")
        projects = self.list()
        project_id = target_id(resolved)
        for project in projects:
            if project.id == project_id:
                return project
        project = Project(
            id=project_id,
            name=resolved.name,
            path=str(resolved),
            added_at=datetime.now(UTC).isoformat(),
        )
        self._save([*projects, project])
        return project

    def remove(self, project_id: str) -> bool:
        """Remove ``project_id`` from the registry; False when it was not registered."""
        projects = self.list()
        remaining = [project for project in projects if project.id != project_id]
        if len(remaining) == len(projects):
            return False
        self._save(remaining)
        return True

    def _save(self, projects: Sequence[Project]) -> None:
        """Write the registry through a temporary file and ``os.replace``."""
        self.config_dir.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"projects": [project.model_dump() for project in projects]}) + "\n"
        handle, temp_name = tempfile.mkstemp(
            dir=self.config_dir, prefix=".projects.", suffix=".tmp"
        )
        temp = Path(temp_name)
        try:
            with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, self.file)
        except BaseException:
            with contextlib.suppress(OSError):
                temp.unlink()
            raise
