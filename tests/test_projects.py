"""Tests for the project registry and the platform state locations."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

from encomm_synapse.paths import default_config_dir, default_state_dir, target_id
from encomm_synapse.projects import ProjectRegistry

FIXTURES = Path(__file__).parent / "fixtures"


def _copy(tmp_path: Path) -> Path:
    root = tmp_path / "work" / "py_small"
    shutil.copytree(FIXTURES / "py_small", root)
    return root


def test_atomic_write_leaves_no_temp_file(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    config = tmp_path / "config"
    registry = ProjectRegistry(config)

    project = registry.add(root)
    assert registry.remove(project.id)

    assert sorted(entry.name for entry in config.iterdir()) == ["projects.json"]
    assert json.loads((config / "projects.json").read_text("utf-8")) == {"projects": []}


def test_corrupted_registry_is_reported(tmp_path: Path) -> None:
    config = tmp_path / "config"
    config.mkdir()
    (config / "projects.json").write_text("{not json", encoding="utf-8")

    with pytest.raises(ValueError, match="project registry"):
        ProjectRegistry(config).list()


def test_missing_folder_is_rejected(tmp_path: Path) -> None:
    registry = ProjectRegistry(tmp_path / "config")

    with pytest.raises(ValueError, match="not a directory"):
        registry.add(tmp_path / "does-not-exist")
    assert registry.list() == []


def test_default_config_dir_is_the_parent_of_the_state_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if sys.platform == "win32":
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    else:
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))

    root = tmp_path / "repo"
    root.mkdir()
    config = default_config_dir()
    assert default_state_dir(root) == config / target_id(root)
    assert default_state_dir(root).parent == config
