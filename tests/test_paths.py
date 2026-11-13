"""Tests for per-target state path derivation."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

from encomm_synapse.paths import db_path, default_state_dir, target_id


def test_target_id_is_stable_lowercase_hex(tmp_path: Path) -> None:
    first = target_id(tmp_path)
    assert re.fullmatch(r"[0-9a-f]{16}", first) is not None
    assert target_id(tmp_path) == first


def test_target_id_differs_for_different_paths(tmp_path: Path) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    assert target_id(first) != target_id(second)


def test_db_path_layout(tmp_path: Path) -> None:
    assert db_path(tmp_path) == tmp_path / "synapse.db"


def test_default_state_dir_ends_with_synapse_and_target_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    identifier = target_id(repo)
    if sys.platform == "win32":
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
        expected = tmp_path / "local" / "synapse" / identifier
    else:
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
        expected = tmp_path / "xdg" / "synapse" / identifier
    assert default_state_dir(repo) == expected
    assert default_state_dir(repo).parent.name == "synapse"
    assert default_state_dir(repo).name == identifier
