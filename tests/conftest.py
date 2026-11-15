"""Keep tests isolated from the operator's real model and project configuration."""

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_user_configuration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Never let a test discover the operator's real auto-diagnose endpoints or keys."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "user-local"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "user-state"))
